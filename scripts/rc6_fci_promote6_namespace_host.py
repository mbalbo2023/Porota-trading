"""Distinct Promote6 FCI namespace fixed isolated stdin actor; NEVER an installed script or authority.

Executed only after a separately reviewed authority, by a single fixed ssh
command. The Python constraints are defense in depth, not a server sandbox.
No CLI or caller-supplied command/SQL/case/path is accepted.
"""
import hashlib
import fcntl
from datetime import datetime, timezone
from contextlib import ExitStack
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import selectors
import stat
import subprocess
import sys
import time
import types

MAX_MODULE=256*1024
MAX_MANIFEST=2*1024**2
MAX_DOCKER=2*1024**2
ROOT=Path('/opt/porota-trading')
DB=ROOT/'data/paper_v17/observer_v17.db'
# Only canonical source needed for read-only identity and the fixed FCI probe.
INSTALLED_PINS = {
    'scripts.porota_rootless_host': '4586807f385f8330f177a93187795fed61b98266b61f2b79c2fde3ec0f2ebd6a',
    'rc6_workspace_identity_contract': '15030afd775c1a10f15c8f1b1b501000a2f075b464571baf54821bfe5893318b',
    'scripts.rc6_operator_intent_read_contract':'c678ccdc773a14d300e26f72ea4b2a2495ebe95dc8405dcfdd54cc44249b6da8',
    'rc6_iol_observation_paths':'0e6d418edb0f6a6f90b0c509287ad0e39cdc5f0dbc248c5daad0329c37fada2c',
    'scripts.rc6_retired_runtime_custody':'51a2ba46364cad87ecca9c07c2a4a14024807e25580204719873366987e3e86f',
}
EXPECTED_BINDING_SHA256='38edee2f798bb266fd76478ad053483e595b1ec75226bbe94ca792b458c9a9ee'
STAGE_NAME = "rc6_fci_promote6_installed_source_stage"
STAGE_PIN = "51d9de9725c2efcea02dfa5fa040103fed0d35f9133831b994abd3eaf9221243"
# No broad sources or resource/census execution in this narrower role.
CONTROL_NAMES=()
IDENTITY_PIN='b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc'
DEVNULL_PIN='82bcaed049b2c9952c492f4661722045d9c68b90c301fc0b50e66fb90fd9a6aa'
# Immutable FCI V1 probe source; reuse only its bounded metadata helper, not
# either consumed one-shot lease, action entrypoint or transport authority.
PROBE_NAME='scripts.rc6_fci_namespace_probe'
PROBE_PIN='86aebe0a22c3465880d4ab2b5fea250bebf115439b1e436a0ec6af0400306d55'
ROLE='EXACT_FCI_PROMOTE6_NAMESPACE_METADATA_ONLY_V1'
HOST_HOLD_SCHEMA='rc6.fci-promote6-namespace-host-hold.v1'
SUCCESS_SCHEMA='rc6.fci-promote6-namespace-host-wire.v1'
ORIGINAL={
    'original_promotion_run_id':52823588537,
    'runtime_receipt_sha256':'6b3bcf3a8871079ad417f440c432e78623c07c7af65a63e3ea24eea5d836f825',
    'source_sha':'59b30ab6082572754882f93b1752a8ae1652e94d',
    'source_tree':'ee302790f9a8d2f3efff3c3c4949fa6a0fa3fbfc',
    'historical_host_procedure':'BLOQUEADO',
    'physical_sidecar_changes':'NO_VERIFICADO', 'server_enforced_read_only':False,
    'refresh_authority':False,'archive_authority':False,'mutation_authority':False,'automatic_go':False,
}
HOST_STAGES=frozenset({
    'REQUEST','HOST_IDENTITY','FIXED_NULL','INSTALLED_SOURCE','MEMORY_IMPORT','LOCKS',
    'DISK_METADATA_BEFORE','DISK_METADATA_AFTER',
    'SIDECARS_BEFORE','CURRENT_RELEASE_BEFORE','DOCKER_BOUNDARY_BEFORE','ROLE_INSPECTION_BEFORE',
    'DATABASE_BEFORE','OPERATOR_PAUSE_BEFORE','FCI_NAMESPACE_BEFORE',
    'SIDECARS_AFTER','CURRENT_RELEASE_AFTER','DOCKER_BOUNDARY_AFTER','ROLE_INSPECTION_AFTER',
    'DATABASE_AFTER','OPERATOR_PAUSE_AFTER','FCI_NAMESPACE_AFTER','COMPARE_BINDING',
    'SOURCE_REVERIFY','LOCK_RECHECK','WIRE_OUTPUT',
})
_STAGE='REQUEST'
_INSTALLED_SUBSTAGE='INTERNAL_UNVERIFIED'
_STAGE_STAGES=frozenset()
_NULL_PAIR=None

def stage(name):
    global _STAGE
    need(name in HOST_STAGES)
    _STAGE=name


def host_hold(stage_name,installed_substage=None):
    need(stage_name in HOST_STAGES)
    result={'schema':HOST_HOLD_SCHEMA,'role':ROLE,'state':'HOLD','stage':stage_name,
            'historical_integral_audit':'BLOQUEADO','reason':stage_name+'_UNVERIFIED',**ORIGINAL,
            'current_binding':'NO_VERIFICADO','real_orders_sent':None}
    if stage_name in ('INSTALLED_SOURCE','SOURCE_REVERIFY'):
        result['installed_substage']=installed_substage or 'INTERNAL_UNVERIFIED'
    else:
        need(installed_substage is None)
    return result


class Hold(ValueError):
    pass


def need(ok):
    if not ok:
        raise Hold('POSTDEPLOY_HOST_UNVERIFIED')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def strict(raw,limit):
    need(type(raw) is bytes and 0<len(raw)<=limit)
    def pairs(rows):
        result={}
        for k,v in rows:
            need(k not in result); result[k]=v
        return result
    def bad(_):
        raise Hold('POSTDEPLOY_HOST_UNVERIFIED')
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)


def hexid(v,n):
    return type(v) is str and re.fullmatch('[0-9a-f]{'+str(n)+'}',v) is not None and v!='0'*n


def normalized(raw):
    return json.dumps(raw,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def check_installed(stage_module,home,expected):
    global _INSTALLED_SUBSTAGE
    _INSTALLED_SUBSTAGE='INTERNAL_UNVERIFIED'
    try:
        return stage_module.installed_sources(home,expected,expected['release_manifest_sha256'],1000)
    except stage_module.InstalledHold as exc:
        need(exc.stage in stage_module.STAGES)
        _INSTALLED_SUBSTAGE=exc.stage
        raise Hold('INSTALLED_SOURCE_UNVERIFIED') from None


class MemoryLoader(importlib.abc.MetaPathFinder,importlib.abc.Loader):
    def __init__(self, modules):
        self.modules=modules
        self.base=tuple(sys.path)
    def find_spec(self,fullname,path=None,target=None):
        if fullname in self.modules:
            return importlib.util.spec_from_loader(fullname,self,origin='/__rc6_reviewed_memory__/'+fullname.replace('.','/')+'.py')
        if fullname=='scripts' or fullname.startswith('scripts.'):
            raise ImportError('NON_REVIEWED_HOST_MODULE')
        return None
    def rc6_reviewed_source_sha256(self,module_name):
        need(module_name in self.modules)
        return sha(self.modules[module_name])
    def create_module(self,spec):
        return None
    def exec_module(self,module):
        # Host modules derive REPO from __file__. Point at a synthetic,
        # inaccessible namespace, remove their sys.path insertions in finally.
        module.__file__='/__rc6_reviewed_memory__/'+module.__name__.replace('.','/')+'.py'
        try:
            exec(compile(self.modules[module.__name__],module.__file__,'exec'),module.__dict__)
        finally:
            sys.path[:]=self.base


def install_loader(modules):
    need(type(modules) is dict and set(modules)==set(INSTALLED_PINS)|{PROBE_NAME})
    need(not set(modules)&set(sys.modules) and 'scripts' not in sys.modules)
    package=types.ModuleType('scripts'); package.__path__=[]; sys.modules['scripts']=package
    # Python is -I -B -S; only stdlib paths may be ambient.
    need(all(Path(p).is_absolute() and (p.startswith('/usr/lib/python') or p.startswith('/usr/local/lib/python')) for p in sys.path))
    loader=MemoryLoader(modules); sys.meta_path.insert(0,loader)
    return loader


def readonly_hook(event,args):
    if event in {'socket.__new__','socket.connect','socket.getaddrinfo','os.system','os.exec',
                 'os.posix_spawn','os.fork','os.forkpty','os.mkdir','os.rmdir','os.remove','os.rename',
                 'os.chmod','os.chown','os.link','os.symlink','os.truncate','os.utime','os.setxattr',
                 'os.removexattr','os.chdir','os.chroot','ctypes.dlopen','ctypes.dlsym'}:
        raise Hold('POSTDEPLOY_HOST_IO_DENIED')
    if event=='open':
        flags=args[2]
        need(type(flags) is int and not flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND))
    if event=='sqlite3.connect':
        need(args[0]==DB.as_uri()+'?mode=ro')
    # Child processes restricted after canonical module import, before capture.
    if event=='subprocess.Popen':
        executable,argv,cwd,env=args
        need(executable=='/usr/bin/docker' and type(argv) in (tuple,list) and cwd=='/'
             and env==_EXPECTED_ENV and exact_docker_argv(tuple(argv)))


_EXPECTED_ROLES={}
_SOCKET=None
_PAUSE_PROBE=None
_EXPECTED_ENV=None


def exact_docker_argv(argv):
    if type(argv) is not tuple or len(argv)<4 or argv[:3]!=('/usr/bin/docker','--host',str(_SOCKET)):
        return False
    tail=argv[3:]
    if tail==('info','--format','{{json .}}'):
        return True
    if len(tail)==3 and tail[:2]==('container','inspect'):
        return tail[2] in _EXPECTED_ROLES.values()
    if tail==('container','exec',_EXPECTED_ROLES.get('observer'),'/usr/bin/timeout','--signal=TERM','--kill-after=2s','12s','python','-B','-c',_PAUSE_PROBE):
        return True
    return False


def bounded_docker_run(argv, *, timeout, env, cwd, **_):
    # The canonical Docker APIs retain their guards, but pipe reads and the
    # PAUSE probe now have hard bounds including a container-side deadline.
    argv=tuple(argv)
    if argv[3:]==('container','exec',_EXPECTED_ROLES.get('observer'),'python','-B','-c',_PAUSE_PROBE):
        argv=argv[:6]+('/usr/bin/timeout','--signal=TERM','--kill-after=2s','12s')+argv[6:]
    need(exact_docker_argv(argv) and cwd=='/' and type(timeout) in (int,float))
    timeout=min(timeout+5,24)
    deadline=time.monotonic()+timeout
    need(_NULL_PAIR is not None)
    stdin_fd,stderr_fd=_NULL_PAIR.streams()
    with subprocess.Popen(argv,stdin=stdin_fd,stdout=subprocess.PIPE,
                          stderr=stderr_fd,env=env,cwd=cwd,close_fds=True) as p, selectors.DefaultSelector() as sel:
        try:
            sel.register(p.stdout,selectors.EVENT_READ)
            out=bytearray()
            while sel.get_map():
                wait=deadline-time.monotonic(); need(wait>0)
                for key,_ in sel.select(wait):
                    data=os.read(key.fd,8192)
                    if not data: sel.unregister(key.fileobj)
                    else: out.extend(data);need(len(out)<=MAX_DOCKER)
            rc=p.wait(timeout=max(.001,deadline-time.monotonic()))
            return subprocess.CompletedProcess(argv,rc,bytes(out).decode('utf-8'),'')
        finally:
            if p.poll() is None: p.kill()


def sidecars():
    # Existing exact WAL and SHM only, never create them, never claim physical
    # byte or atime immutability (SQLite RO may coordinate preexisting SHM).
    seen=[]
    for p in (DB,Path(str(DB)+'-wal'),Path(str(DB)+'-shm')):
        m=p.lstat()
        need(p.resolve(strict=True)==p and stat.S_ISREG(m.st_mode) and m.st_nlink==1)
        seen.append((m.st_dev,m.st_ino,m.st_uid))
    need(len({m[0] for m in seen})==len({m[2] for m in seen})==1 and len({m[1] for m in seen})==3
         and not Path(str(DB)+'-journal').exists() and not Path(str(DB)+'-journal').is_symlink())
    return tuple(seen)


def binding(host,identity,expected,sides,phase):
    need(phase in ('BEFORE','AFTER'))
    stage('SIDECARS_'+phase)
    need(sidecars()==sides)
    stage('CURRENT_RELEASE_'+phase)
    current,_=host.read_release_state(identity)
    need(current['phase']=='COMPLETE' and all(current[k]==expected[k] for k in ('source_sha','source_tree','image_id','attempt','roles','database','operator_pause','release_manifest_sha256'))
         and host.paper_only_runtime(current) and current.get('market_provider')=='IOL_REST')
    manager=host.Host(ROOT,identity)
    stage('DOCKER_BOUNDARY_'+phase)
    daemon=manager.boundary();need(daemon==current['daemon_id'])
    stage('ROLE_INSPECTION_'+phase)
    rows={}
    inspected=None
    for role in ('dashboard','observer'):
        item=manager.check_role(current,role); state=item.get('State',{})
        need(item['Id']==expected['roles'][role] and state.get('Running') is True and state.get('Restarting') is False
             and type(state.get('Pid')) is int and state['Pid']>0 and type(item.get('RestartCount')) is int
             and item['RestartCount']>=0 and type(state.get('StartedAt')) is str)
        rows[role]=(state['Pid'],state['StartedAt'],item['RestartCount'])
        if role=='observer': inspected=item
    stage('DATABASE_'+phase)
    need(sidecars()==sides and host.database_snapshot(DB)==expected['database'] and sidecars()==sides)
    stage('OPERATOR_PAUSE_'+phase)
    pause=expected['operator_pause']['intent']
    need(manager.read_operator_pause()==pause and manager.observe_transition_pause(current,pause)=='OPERATOR_NO_GO_PENDING_EXPLICIT_REARM')
    need(sidecars()==sides)
    return manager,current,inspected,(daemon,rows)

def capture_fci_namespace(probe,paths,uid,observer):
    """Fixed eight lstat observations, exact role mount was verified by binding()."""
    need(tuple(paths.FILES)==probe.FILES and tuple(paths.LEGACY_FILES)==probe.LEGACY_FILES
         and set(paths.LEGACY_ENV)==set(probe.LEGACY_ENV) and paths.HOST_ROOT==probe.ROOT
         and str(paths.CONTAINER_ROOT)==probe.CONTAINER_ROOT and paths.ROOT_ENV==probe.ROOT_ENV
         and paths.CACHE_ENV==probe.CACHE_ENV)
    def metadata():
        root_md=probe._dir(probe.ROOT)
        rows={}
        fingerprints={}
        for name in (*probe.FILES,*probe.LEGACY_FILES):
            try:
                m=(probe.ROOT/name).lstat()
            except FileNotFoundError:
                rows[name]={'present':False,'logical_bytes':None,'allocated_bytes':None,'same_device_as_root':None}
                fingerprints[name]=None
                continue
            need(type(m.st_size) is int and 0<=m.st_size<=2**63-1
                 and type(m.st_blocks) is int and 0<=m.st_blocks<=((2**63-1)//512))
            rows[name]={'present':True,'logical_bytes':m.st_size,'allocated_bytes':m.st_blocks*512,
                        'same_device_as_root':m.st_dev==root_md.st_dev}
            fingerprints[name]=(probe._fingerprint(m),m.st_blocks)
        need(probe._fingerprint(probe._dir(probe.ROOT))==probe._fingerprint(root_md))
        return rows,fingerprints,probe._fingerprint(root_md)
    first=metadata()
    result=probe.capture(probe.ROOT,uid,observer)
    second=metadata();need(first==second)
    need(all(result['files'][name]['present']==row['present'] for name,row in first[0].items()))
    return result,first[0],first[1:]


def capture_disk_metadata(probe):
    """Fixed application and writer directory filesystem counters only; no walk or file reads."""
    out={}
    for label,path in (('application_root',ROOT),('writer_root',probe.ROOT)):
        before=probe._dir(path)
        value=os.statvfs(path)
        after=probe._dir(path)
        def ident(m):return m.st_dev,m.st_ino,m.st_mode,m.st_uid
        need(ident(before)==ident(after) and type(before.st_dev) is int and 0<=before.st_dev<=2**63-1)
        unit=value.f_frsize
        need(type(unit) is int and 1<=unit<=2**20 and all(type(x) is int and 0<=x<=2**63-1
             for x in (value.f_blocks,value.f_bfree,value.f_bavail,value.f_files,value.f_ffree,value.f_favail))
             and 0<=value.f_bavail<=value.f_bfree<=value.f_blocks<=((2**63-1)//unit)
             and 0<=value.f_favail<=value.f_ffree<=value.f_files)
        out[label]={'device':before.st_dev,'block_unit_bytes':unit,'total_bytes':value.f_blocks*unit,
                    'free_bytes':value.f_bfree*unit,'available_bytes':value.f_bavail*unit,
                    'total_inodes':value.f_files,'free_inodes':value.f_ffree,'available_inodes':value.f_favail}
    return out


def _observe(request):
    global _SOCKET,_EXPECTED_ROLES,_PAUSE_PROBE,_EXPECTED_ENV,_NULL_PAIR
    stage('REQUEST')
    need(type(request) is dict and set(request)=={'expected','metadata_id','metadata_region','stage_source','identity_guard','devnull_source','probe_source','diagnostic_role'})
    expected=request['expected']
    need(request['diagnostic_role']==ROLE and type(expected) is dict
         and set(expected)=={'attempt', 'image_id', 'mutation_authority', 'original_promotion_run_id', 'release_manifest_sha256', 'state', 'runtime_receipt_sha256', 'current_runtime_state', 'physical_installation', 'schema', 'source_sha', 'database', 'source_tree', 'admission_authority', 'release_authority', 'automatic_go', 'roles', 'integral_audit', 'role', 'initial_health', 'operator_pause', 'host_procedure'}
         and expected.get('schema')=='rc6.fci-failed-physical-diagnostic-admission.v1'
         and expected.get('role')==ROLE
         and expected.get('state')=='BLOCKED_RELEASE_PHYSICAL_ONLY' and expected.get('host_procedure')=='BLOQUEADO'
         and expected.get('integral_audit')=='BLOQUEADO' and expected.get('current_runtime_state')=='NO_VERIFICADO'
         and expected.get('physical_installation')=='DESPLEGADO' and expected.get('initial_health')=='VALIDADO_RUNTIME'
         and expected.get('attempt')=='52823588537-1'
         and all(type(expected.get(k)) is type(ORIGINAL[k]) and expected[k]==ORIGINAL[k] for k in ('source_sha','source_tree','original_promotion_run_id','runtime_receipt_sha256'))
         and all(expected.get(k) is False for k in ('release_authority','admission_authority','mutation_authority','automatic_go')))
    need(sha(normalized(expected))==EXPECTED_BINDING_SHA256)
    need(all(type(request[k]) is bytes and 0<len(request[k])<=MAX_MODULE for k in ('identity_guard','devnull_source','probe_source','stage_source')))
    need(sha(request['identity_guard'])==IDENTITY_PIN and sha(request['devnull_source'])==DEVNULL_PIN
         and sha(request['probe_source'])==PROBE_PIN)
    need(sha(request['stage_source'])==STAGE_PIN)
    stage_module=types.ModuleType(STAGE_NAME)
    exec(compile(request['stage_source'],'<reviewed-installed-stage>','exec'),stage_module.__dict__)
    need(stage_module.INSTALLED_PINS==INSTALLED_PINS)
    stage('HOST_IDENTITY')
    guard=types.ModuleType('_rc6_fixed_do_identity')
    exec(compile(request['identity_guard'],'<reviewed-do-identity>','exec'),guard.__dict__)
    guard.verify_fixed_account();guard.verify(request['metadata_id'],request['metadata_region'])
    home=Path(pwd.getpwuid(1000).pw_dir);need(home.is_absolute())
    stage('FIXED_NULL')
    # Independently hash-pinned fixed helper; no caller path/command, no loader
    # fallback, never O_RDWR. The vetted null character-device descriptors
    # are the only non-read open before the strict audit hook is installed.
    null_name='_rc6_fixed_metadata_devnull'
    need(null_name not in sys.modules)
    null_module=types.ModuleType(null_name);sys.modules[null_name]=null_module
    exec(compile(request['devnull_source'],'<reviewed-fixed-null>','exec'),null_module.__dict__)
    with null_module.fixed_null_streams() as pair:
        _NULL_PAIR=pair
        try:
            sys.addaudithook(readonly_hook)
            stage('INSTALLED_SOURCE')
            sources,manifest_before=check_installed(stage_module,home,expected)
            stage('MEMORY_IMPORT')
            install_loader({**sources,PROBE_NAME:request['probe_source']})
            from scripts import porota_rootless_host as host
            from scripts import rc6_fci_namespace_probe as probe
            import rc6_iol_observation_paths as paths
            identity=host.Identity.current();need(identity.uid==1000 and identity.name=='porotaadmin')
            _SOCKET='unix://'+str(identity.socket);_EXPECTED_ROLES=expected['roles']
            _PAUSE_PROBE=host.OPERATOR_PAUSE_PROBE;_EXPECTED_ENV=identity.environment()
            start=datetime.now(timezone.utc)
            original=host.Docker
            class FixedDocker(original):
                def __init__(self,identity):
                    super().__init__(identity,run=bounded_docker_run)
            host.Docker=FixedDocker
            # Existing admission SH -> deploy SH -> source-cycle SH; never create,
            # migrate or chmod a lock. No claim, no timer or container mutation.
            stage('LOCKS')
            with ExitStack() as stack:
                locks=[]
                for filename in (host.DEPLOY_ADMISSION_LOCK,'deploy.lock','iol-source-cycle.lock'):
                    path=identity.state/filename;fd=host.private_lock_fd(path,identity.uid,create=False)
                    stack.callback(os.close,fd)
                    fcntl.flock(fd,fcntl.LOCK_SH|fcntl.LOCK_NB)
                    host.private_lock_fd(path,identity.uid,existing_fd=fd)
                    if filename=='iol-source-cycle.lock':need(os.fstat(fd).st_size==0)
                    locks.append((path,fd))
                stage('SIDECARS_BEFORE')
                sides=sidecars()
                manager,current,observer,before=binding(host,identity,expected,sides,'BEFORE')
                stage('FCI_NAMESPACE_BEFORE')
                fci=capture_fci_namespace(probe,paths,identity.uid,observer)
                stage('DISK_METADATA_BEFORE')
                disk_before=capture_disk_metadata(probe)
                manager2,current2,observer2,after=binding(host,identity,expected,sides,'AFTER')
                stage('FCI_NAMESPACE_AFTER')
                fci2=capture_fci_namespace(probe,paths,identity.uid,observer2)
                stage('DISK_METADATA_AFTER')
                disk_after=capture_disk_metadata(probe)
                need(all(disk_before[n][k]==disk_after[n][k] for n in disk_before
                         for k in ('device','block_unit_bytes','total_bytes','total_inodes')))
                stage('COMPARE_BINDING')
                need(before==after and fci==fci2 and probe._config(observer2)==probe._config(observer))
                stage('SOURCE_REVERIFY')
                _,manifest_after=check_installed(stage_module,home,expected)
                need(manifest_before==manifest_after)
                stage('LOCK_RECHECK')
                for path,fd in locks:host.private_lock_fd(path,identity.uid,existing_fd=fd)
                end=datetime.now(timezone.utc)
                wire={'schema':SUCCESS_SCHEMA,'role':ROLE,'fci_namespace':fci[0],'file_metadata':fci[1],**ORIGINAL,
                      'current_binding':'OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE','real_orders_sent':0,
                      'historical_integral_audit':'BLOQUEADO',
                      'window_start':start.isoformat().replace('+00:00','Z'),
                      'window_end':end.isoformat().replace('+00:00','Z'),
                      'canonical_data_bind_verified':True,'disk_metadata':{'before':disk_before,'after':disk_after}}
                need(len(normalized(wire))<16384)
                return wire
        finally:
            _NULL_PAIR=None


def main(request):
    # Only bounded reviewed stages/reasons. Never serialize an exception,
    # private context, DB contents, secret values, child stderr, or a proof
    # of current binding on HOLD even after partial observation.
    stage('REQUEST')
    try:
        wire=_observe(request)
        stage('WIRE_OUTPUT')
        raw=normalized(wire);need(0<len(raw)<16384)
        sys.stdout.buffer.write(raw)
        return 0
    except BaseException:
        try:
            raw=normalized(host_hold(_STAGE,_INSTALLED_SUBSTAGE if _STAGE in ('INSTALLED_SOURCE','SOURCE_REVERIFY') else None));need(0<len(raw)<16384)
            sys.stdout.buffer.write(raw)
        except BaseException:
            pass  # No usable wire; launcher must fail closed independently.
        return 2


if __name__=='__main__':
    raise SystemExit(main(RC6_FIXED_REQUEST))
