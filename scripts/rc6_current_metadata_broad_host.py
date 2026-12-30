"""Distinct broader current metadata fixed isolated stdin actor; NEVER an installed script or authority.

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
CONTROL_PINS = {'scripts.rc6_failed_physical_current_metadata': '515efbed6da0d290018d2ec953122bd01ff426d1180d237d0a099ba29c720c14', 'scripts.rc6_failed_physical_current_metadata_producer': '687db02b11c7458e2c938bd602a74394e484e6b58d5cb5c8d3b5c8a911179de9', 'scripts.rc6_retired_v3_metadata_census_max': '255cd8b52443f8b5d6179c7ba266805d9c08ab8b78d1af3f91f31f7c95703642'}
CONTROL_NAMES=tuple(CONTROL_PINS)
RESOURCE_PIN="73474d713b589eb172ffe8099331cc69f5bc1b6eeb6c607f8f2839f21c052cb2"
IDENTITY_PIN='b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc'
DEVNULL_PIN='82bcaed049b2c9952c492f4661722045d9c68b90c301fc0b50e66fb90fd9a6aa'
# Immutable FCI V1 probe source; reuse only its bounded metadata helper, not
# either consumed one-shot lease, action entrypoint or transport authority.
PROBE_NAME='scripts.rc6_fci_namespace_probe'
PROBE_PIN='86aebe0a22c3465880d4ab2b5fea250bebf115439b1e436a0ec6af0400306d55'
ROLE='EXACT_FAILED_PHYSICAL_BROAD_CURRENT_METADATA_ONLY_V1'
HOST_HOLD_SCHEMA='rc6.current-metadata-host-hold-wire.v1'
SUCCESS_SCHEMA='rc6.current-metadata-host-wire.v2'
ORIGINAL={
    'original_promotion_run_id':52764168258,
    'runtime_receipt_sha256':'2ba58df16bd838a78425044a9231b09aa2e1737f45d035b906904a3781a03198',
    'source_sha':'c2c334897bb9579256586529d4fa72b6b91bc2ee',
    'source_tree':'1e2a554a777d4a5bc98ba4febdf0256ae4122754',
    'historical_host_procedure':'BLOQUEADO',
    'physical_sidecar_changes':'NO_VERIFICADO', 'server_enforced_read_only':False,
    'refresh_authority':False,'archive_authority':False,'mutation_authority':False,'automatic_go':False,
}
HOST_STAGES=frozenset({
    'REQUEST','HOST_IDENTITY','FIXED_NULL','INSTALLED_SOURCE','MEMORY_IMPORT','LOCKS',
    'SIDECARS_BEFORE','CURRENT_RELEASE_BEFORE','DOCKER_BOUNDARY_BEFORE','ROLE_INSPECTION_BEFORE',
    'DATABASE_BEFORE','OPERATOR_PAUSE_BEFORE','METADATA_BEFORE','RESOURCE_BEFORE','FCI_NAMESPACE_BEFORE','RETIRED_DECLARATION','RETIRED_CENSUS',
    'SIDECARS_AFTER','CURRENT_RELEASE_AFTER','DOCKER_BOUNDARY_AFTER','ROLE_INSPECTION_AFTER',
    'DATABASE_AFTER','OPERATOR_PAUSE_AFTER','METADATA_AFTER','RESOURCE_AFTER','FCI_NAMESPACE_AFTER','COMPARE_BINDING','SOURCE_REVERIFY','LOCK_RECHECK','WIRE_OUTPUT',
})
_STAGE='REQUEST'
_NULL_PAIR=None

def stage(name):
    global _STAGE
    need(name in HOST_STAGES)
    _STAGE=name


def host_hold(stage_name):
    need(stage_name in HOST_STAGES)
    return {'schema':HOST_HOLD_SCHEMA,'role':ROLE,'state':'HOLD','stage':stage_name,
            'historical_integral_audit':'BLOQUEADO',
            'reason':stage_name+'_UNVERIFIED',**ORIGINAL,
            'current_binding':'NO_VERIFICADO','real_orders_sent':None}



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


def read_exact(path, limit, uid, *, private):
    """Fixed paths only; ancestor aliases, foreign ownership and byte races deny."""
    path=Path(path)
    need(path.is_absolute() and '..' not in path.parts)
    for ancestor in (path,*path.parents):
        meta=ancestor.lstat()
        need(not stat.S_ISLNK(meta.st_mode))
        if ancestor!=path:
            need(stat.S_ISDIR(meta.st_mode) and not meta.st_mode&0o022)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as f:
        before=os.fstat(f.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and before.st_uid==uid
             and (not before.st_mode & (0o077 if private else 0o022))
             and 0<before.st_size<=limit)
        raw=f.read(limit+1)
        after=os.fstat(f.fileno())
    def identity(m):
        return m.st_dev,m.st_ino,m.st_size,m.st_mode,m.st_uid,m.st_nlink,m.st_mtime_ns,m.st_ctime_ns
    need(len(raw)==before.st_size and identity(before)==identity(after)==identity(path.lstat()))
    return raw


def installed_sources(home, expected, release_digest, uid):
    # Independent immutable runtime.json release-manifest digest MUST be given.
    need(uid==1000 and hexid(release_digest,64) and hexid(expected.get('source_sha'),40))
    state=home/'.local/state/porota-rc6'
    release_dir=state/'releases'/expected['source_sha']
    for p in (home,state,state/'releases',release_dir,release_dir/'source'):
        m=p.lstat(); need(stat.S_ISDIR(m.st_mode) and m.st_uid==uid and not m.st_mode&0o022)
    current_raw=read_exact(state/'current.json',MAX_MANIFEST,uid,private=True)
    current=strict(current_raw,MAX_MANIFEST)
    coords=('source_sha','source_tree','image_id','attempt')
    need(type(current) is dict and current.get('schema')=='porota.rootless.deploy.v1'
         and current.get('state')=='VALIDADO_RUNTIME' and current.get('phase')=='COMPLETE'
         and all(current.get(k)==expected.get(k) for k in coords)
         and current.get('roles')==expected.get('roles') and current.get('database')==expected.get('database')
         and current.get('operating_mode')=='PRODUCTION_PAPER' and current.get('execution_mode')=='SIMULATION'
         and type(current.get('real_orders_sent')) is int and current['real_orders_sent']==0
         and current.get('release_manifest_sha256')==release_digest
         and current.get('operator_pause')==expected.get('operator_pause'))
    release_raw=read_exact(release_dir/'release.json',MAX_MANIFEST,uid,private=True)
    need(sha(release_raw)==release_digest)
    release=strict(release_raw,MAX_MANIFEST)
    need(type(release) is dict and release.get('schema')=='porota.release.v1'
         and all(release.get(k)==expected[k] for k in coords[:3])
         and release.get('operating_mode')=='PRODUCTION_PAPER' and release.get('execution_mode')=='SIMULATION'
         and release.get('real_order_capability')=='BLOCKED' and type(release.get('real_orders_sent_required')) is int
         and release['real_orders_sent_required']==0)
    member=release['members']['porota-deploy-bundle-v2-manifest.json']
    manifest_raw=read_exact(ROOT/'data/deploy/porota-deploy-bundle-v2-manifest.json',MAX_MANIFEST,uid,private=False)
    need(sha(manifest_raw)==member['sha256'] and len(manifest_raw)==member['bytes'])
    manifest=strict(manifest_raw,MAX_MANIFEST)
    need(manifest.get('schema_version')==1 and manifest.get('status')=='GREEN'
         and type(manifest.get('files')) is list and type(manifest.get('file_count')) is int
         and len(manifest['files'])==manifest['file_count'])
    rows={}
    for row in manifest['files']:
        need(type(row) is dict and set(row)=={'path','sha256','bytes'} and type(row['path']) is str
             and row['path'] not in rows and hexid(row['sha256'],64)
             and type(row['bytes']) is int and row['bytes']>=0)
        rows[row['path']]=row
    modules={}
    for name,pin in INSTALLED_PINS.items():
        rel=name.replace('.','/')+'.py'; row=rows[rel]
        path=release_dir/'source'/rel
        # All intervening source directories are owner-private and unaliased.
        for p in path.parents:
            if p==release_dir: break
            m=p.lstat();need(stat.S_ISDIR(m.st_mode) and m.st_uid==uid and not m.st_mode&0o077)
        raw=read_exact(path,MAX_MODULE,uid,private=True)
        need(row['sha256']==pin==sha(raw) and len(raw)==row['bytes'])
        modules[name]=raw
    # Read current/manifest again, before execution; also after all samples.
    need(read_exact(state/'current.json',MAX_MANIFEST,uid,private=True)==current_raw)
    return modules,(sha(current_raw),sha(release_raw),sha(manifest_raw))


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
    need(type(modules) is dict and set(modules)==set(INSTALLED_PINS)|set(CONTROL_NAMES)|{PROBE_NAME})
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
_RESOURCE_PROBE=None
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
    # Only the exact canonical installed three-field cgroup probe, on exact
    # named role + matching container. No generalized exec or caller command.
    if _RESOURCE_PROBE is not None:
        for role in ('dashboard','observer'):
            if tail==('container','exec',_EXPECTED_ROLES.get(role),'/usr/bin/timeout','--signal=TERM',
                     '--kill-after=2s','12s','python','-B','-c',_RESOURCE_PROBE,role):
                return True
    return False


def bounded_docker_run(argv, *, timeout, env, cwd, **_):
    # The canonical Docker APIs retain their guards, but pipe reads and the
    # PAUSE probe now have hard bounds including a container-side deadline.
    argv=tuple(argv)
    if argv[3:]==('container','exec',_EXPECTED_ROLES.get('observer'),'python','-B','-c',_PAUSE_PROBE):
        argv=argv[:6]+('/usr/bin/timeout','--signal=TERM','--kill-after=2s','12s')+argv[6:]
    elif _RESOURCE_PROBE is not None and any(
        argv[3:]==('container','exec',_EXPECTED_ROLES.get(role),'python','-B','-c',_RESOURCE_PROBE,role)
        for role in ('dashboard','observer')):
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
    """Exact existing FCI probe, under the caller's common physical fences."""
    need(tuple(paths.FILES)==probe.FILES and tuple(paths.LEGACY_FILES)==probe.LEGACY_FILES
         and set(paths.LEGACY_ENV)==set(probe.LEGACY_ENV) and paths.HOST_ROOT==probe.ROOT
         and str(paths.CONTAINER_ROOT)==probe.CONTAINER_ROOT and paths.ROOT_ENV==probe.ROOT_ENV and paths.CACHE_ENV==probe.CACHE_ENV)
    return probe.capture(probe.ROOT,uid,observer)


def _observe(request):
    global _SOCKET,_EXPECTED_ROLES,_PAUSE_PROBE,_RESOURCE_PROBE,_EXPECTED_ENV,_NULL_PAIR
    stage('REQUEST')
    need(type(request) is dict and set(request)=={'expected','metadata_id','metadata_region','metadata_sources','identity_guard','devnull_source','probe_source','diagnostic_role'})
    expected=request['expected']
    need(request['diagnostic_role']==ROLE and type(expected) is dict
         and set(expected)=={'attempt', 'image_id', 'mutation_authority', 'original_promotion_run_id', 'release_manifest_sha256', 'state', 'runtime_receipt_sha256', 'current_runtime_state', 'physical_installation', 'schema', 'source_sha', 'database', 'source_tree', 'admission_authority', 'release_authority', 'automatic_go', 'roles', 'integral_audit', 'role', 'initial_health', 'operator_pause', 'host_procedure'}
         and expected.get('schema')=='rc6.fci-failed-physical-diagnostic-admission.v1'
         and expected.get('role')=='EXACT_FCI_NAMESPACE_FAILURE_METADATA_ONLY'
         and expected.get('state')=='BLOCKED_RELEASE_PHYSICAL_ONLY' and expected.get('host_procedure')=='BLOQUEADO'
         and expected.get('integral_audit')=='BLOQUEADO' and expected.get('current_runtime_state')=='NO_VERIFICADO'
         and all(type(expected.get(k)) is type(ORIGINAL[k]) and expected[k]==ORIGINAL[k] for k in ('source_sha','source_tree','original_promotion_run_id','runtime_receipt_sha256'))
         and all(expected.get(k) is False for k in ('release_authority','admission_authority','mutation_authority','automatic_go')))
    need(all(type(request[k]) is bytes and 0<len(request[k])<=MAX_MODULE for k in ('identity_guard','devnull_source','probe_source')))
    need(sha(request['identity_guard'])==IDENTITY_PIN and sha(request['devnull_source'])==DEVNULL_PIN
         and sha(request['probe_source'])==PROBE_PIN)
    controls=request['metadata_sources']
    need(type(controls) is dict and set(controls)==set(CONTROL_PINS)
         and all(type(raw) is bytes and 0<len(raw)<=MAX_MODULE and sha(raw)==CONTROL_PINS[name]
                 for name,raw in controls.items()))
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
            sources,manifest_before=installed_sources(home,expected,expected['release_manifest_sha256'],1000)
            stage('MEMORY_IMPORT')
            install_loader({**sources,**controls,PROBE_NAME:request['probe_source']})
            from scripts import porota_rootless_host as host
            from scripts import rc6_failed_physical_current_metadata as meta
            from scripts import rc6_failed_physical_current_metadata_producer as producer
            from scripts import rc6_retired_v3_metadata_census_max as census
            from scripts import rc6_fci_namespace_probe as probe
            import rc6_iol_observation_paths as paths
            meta.validate_expected(expected)
            identity=host.Identity.current();need(identity.uid==1000 and identity.name=='porotaadmin')
            need(type(host.RESOURCE_PROBE) is str and sha(host.RESOURCE_PROBE.encode())==RESOURCE_PIN)
            _SOCKET='unix://'+str(identity.socket);_EXPECTED_ROLES=expected['roles']
            _PAUSE_PROBE=host.OPERATOR_PAUSE_PROBE;_RESOURCE_PROBE=host.RESOURCE_PROBE;_EXPECTED_ENV=identity.environment()
            adapter=sys.modules[__name__]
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
                stage('RETIRED_DECLARATION')
                historical=producer.historical_declaration(current)
                stage('METADATA_BEFORE')
                first=producer._sources(adapter,identity,manifest_before)
                configured=producer._stable_inspects(manager,current,observer)
                stage('RESOURCE_BEFORE')
                effective=producer.sample_resources(manager,current,host)
                stage('FCI_NAMESPACE_BEFORE')
                fci=capture_fci_namespace(probe,paths,identity.uid,observer)
                stage('RETIRED_CENSUS')
                census_result=census.observe(ROOT,expected['database'],identity.uid)
                census_result=census.decode_receipt(normalized(census_result))
                manager2,current2,observer2,after=binding(host,identity,expected,sides,'AFTER')
                stage('METADATA_AFTER')
                second=producer._sources(adapter,identity,manifest_before)
                configured2=producer._stable_inspects(manager2,current2,observer2)
                stage('RESOURCE_AFTER')
                effective2=producer.sample_resources(manager2,current2,host)
                stage('FCI_NAMESPACE_AFTER')
                fci2=capture_fci_namespace(probe,paths,identity.uid,observer2)
                stage('COMPARE_BINDING')
                need(before==after and first==second and configured==configured2 and effective==effective2
                     and historical==producer.historical_declaration(current2) and fci==fci2
                     and probe._config(observer2)==probe._config(observer))
                stage('SOURCE_REVERIFY')
                _,manifest_after=installed_sources(home,expected,expected['release_manifest_sha256'],1000)
                need(manifest_before==manifest_after)
                stage('LOCK_RECHECK')
                for path,fd in locks:host.private_lock_fd(path,identity.uid,existing_fd=fd)
                end=datetime.now(timezone.utc)
                result=producer.assemble(expected,start.isoformat(),end.isoformat(),before,after,first,
                                         configured,effective,census_result)
                wire={'schema':SUCCESS_SCHEMA,'role':ROLE,'receipt':result,'fci_namespace':fci,**ORIGINAL,
                      'current_binding':'OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE','real_orders_sent':0,
                      'historical_integral_audit':'BLOQUEADO'}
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
            raw=normalized(host_hold(_STAGE));need(0<len(raw)<16384)
            sys.stdout.buffer.write(raw)
        except BaseException:
            pass  # No usable wire; launcher must fail closed independently.
        return 2


if __name__=='__main__':
    raise SystemExit(main(RC6_FIXED_REQUEST))
