"""Successor-only focused regressions, synthetic local data; no SSH/Docker.

The consumed v1 role remains unchanged. Test seams never grant authority.
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import rc6_fci_namespace_host_v2 as host
from scripts import rc6_fci_namespace_transport_v2 as transport
from scripts import rc6_fci_namespace_transport as prior
from scripts import rc6_fci_namespace_probe as probe


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def test_actual_isolated_actor_bad_request_has_only_typed_host_hold():
    # Request fails before link-local identity/credentials/host paths.
    raw=Path(host.__file__).read_bytes()
    result=subprocess.run((sys.executable,'-I','-B','-S','-'),input=b'RC6_FIXED_REQUEST = {}\n'+raw,
                          capture_output=True,timeout=10)
    assert result.returncode==2 and result.stderr==b''
    got=transport.decode_wire(result.stdout,2)
    assert got==host.host_hold('REQUEST') and got['real_orders_sent'] is None
    assert got['current_binding']=='NO_VERIFICADO' and got['mutation_authority'] is False


def test_host_hold_does_not_disclose_exception_or_partial_authority(monkeypatch):
    import io
    stream=io.BytesIO()
    def fail(_):
        host.stage('DOCKER_BOUNDARY_BEFORE')
        raise RuntimeError('DO_NOT_SERIALIZE_EXCEPTION_OR_SECRET')
    monkeypatch.setattr(host,'_observe',fail)
    monkeypatch.setattr(host.sys,'stdout',SimpleNamespace(buffer=stream))
    assert host.main({})==2
    got=stream.getvalue()
    assert b'DO_NOT_SERIALIZE' not in got
    assert transport.decode_wire(got,2)==host.host_hold('DOCKER_BOUNDARY_BEFORE')


def test_real_new_bounded_adapter_preopened_null_reaches_exact_guard_before_child(tmp_path):
    # Reproduce the successor hook / real CPython Popen interaction in an
    # isolated subprocess. A witness aborts the exact Popen audit event before
    # actual executable invocation; no Docker, SSH, network or host access.
    # Host root ownership is simulated solely because the executor's user
    # namespace remaps local /dev/null; inode/device/access/CLOEXEC are real.
    source=Path(host.__file__).parent.parent
    prior_source=Path(prior.__file__).parent.parent
    code=r'''
import os,sys,stat,fcntl
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from scripts import rc6_current_metadata_devnull as n
from scripts import rc6_fci_namespace_host_v2 as h
actual_lstat=Path.lstat;actual_fstat=os.fstat
attrs=('st_dev','st_ino','st_mode','st_uid','st_gid','st_rdev','st_nlink')
def privileged(m):return SimpleNamespace(**dict({k:getattr(m,k) for k in attrs},st_uid=0,st_gid=0))
def name_stat(p):return privileged(actual_lstat(p)) if str(p) in ('/','/dev','/dev/null') else actual_lstat(p)
called=[]; RW=[]
class StopBeforeExecute(Exception):pass
with patch.object(Path,'lstat',name_stat),patch.object(os,'fstat',lambda fd:privileged(actual_fstat(fd))):
    with n.fixed_null_streams() as pair:
        fds=pair.streams();h._NULL_PAIR=pair
        h._SOCKET='unix:///synthetic-never-executed.sock';h._EXPECTED_ENV={}
        argv=('/usr/bin/docker','--host',h._SOCKET,'info','--format','{{json .}}')
        def witness(event,args):
            if event=='open' and args[0]==os.devnull and args[2]&os.O_RDWR:RW.append(True)
            if event=='subprocess.Popen':
                h.readonly_hook(event,args)
                called.append(True);raise StopBeforeExecute()
        sys.addaudithook(witness);sys.addaudithook(h.readonly_hook)
        try:h.bounded_docker_run(argv,timeout=1,env={},cwd='/')
        except StopBeforeExecute:pass
        else:raise AssertionError('process must not launch')
        assert called==[True] and RW==[]
        try:h.bounded_docker_run(argv[:3]+('image','rm','invented'),timeout=1,env={},cwd='/')
        except h.Hold:pass
        else:raise AssertionError('non-allowlisted command')
        try:os.open('/dev/null',os.O_RDWR)
        except h.Hold:pass
        else:raise AssertionError('writable open bypass')
    for fd in fds:
        try:actual_fstat(fd)
        except OSError:pass
        else:raise AssertionError('fd retained after context')
print('successor adapter reached exact guard without child launch')
'''
    env={'PATH':os.environ.get('PATH','/usr/bin:/bin'),'PYTHONPATH':os.pathsep.join(map(str,(source,prior_source))),
         'PYTHONDONTWRITEBYTECODE':'1'}
    result=subprocess.run((sys.executable,'-B','-c',code),env=env,cwd=tmp_path,capture_output=True,timeout=10)
    assert result.returncode==0,result.stderr.decode(errors='replace')
    assert result.stdout==b'successor adapter reached exact guard without child launch\n'


def _success(tmp_path):
    receipt=probe.capture(tmp_path,1000,{'Config':{'Env':[]}})
    return {'schema':host.SUCCESS_SCHEMA,'role':host.ROLE,'receipt':receipt,**host.ORIGINAL,
            'current_binding':'OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE','real_orders_sent':0}


def test_wire_exit_pairing_new_role_immutable_proof_and_no_false_success(tmp_path):
    good=_success(tmp_path)
    blocked=host.host_hold('INSTALLED_SOURCE')
    assert transport.decode_wire(canonical(good),0)==good
    assert transport.decode_wire(canonical(blocked),2)==blocked
    cases=[(good,2),(blocked,0),(blocked,255),(blocked,False),
           ({**blocked,'real_orders_sent':0},2),({**blocked,'current_binding':'OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE'},2),
           ({**blocked,'stage':'PRIVATE_UNSAFE'},2),({**blocked,'reason':'arbitrary sensitive message'},2),
           ({**blocked,'automatic_go':True},2),({**blocked,'refresh_authority':True},2),
           ({**blocked,'role':'EXACT_FCI_NAMESPACE_FAILURE_METADATA_ONLY'},2),({**blocked,'receipt':good['receipt']},2),
           ({**good,'schema':'rc6.fci-diagnostic-host-wire.v1'},0),
           ({**good,'physical_sidecar_changes':'UNCHANGED'},0),({**good,'real_orders_sent':False},0)]
    for value,rc in cases:
        with pytest.raises(transport.TransportHold):transport.decode_wire(canonical(value),rc)
    for raw in (b'',b'{}\n',b'{"role":"x","role":"x"}',canonical(blocked)+b'\n',b'x'*16385):
        with pytest.raises(transport.TransportHold):transport.decode_wire(raw,2)
    for stage in transport.TRANSPORT_STAGES:
        local=transport.transport_hold(stage)
        assert local['schema']!=host.HOST_HOLD_SCHEMA and local['current_binding']=='NO_VERIFICADO'
        with pytest.raises(transport.TransportHold):transport.decode_wire(canonical(local),2)


def _fixed_argv():
    return ('/usr/bin/ssh',*prior.SSH_FLAGS,'-i','/tmp/rc6-audit-ssh-synthetic/key','-o',
            'UserKnownHostsFile=/tmp/rc6-audit-ssh-synthetic/known_hosts','--',
            'porotaadmin@synthetic-never-contacted.invalid',shlex.join(prior.REMOTE_COMMAND))


def _popen_local_exit(raw,rc):
    def local_only(_argv,**kwargs):
        # Actual pipes/return code, but explicit local synthetic Python only;
        # no credentials or remote target touched. Production default remains
        # subprocess.Popen on the exact reviewed SSH command.
        code='import sys;sys.stdin.buffer.read();sys.stdout.buffer.write(bytes.fromhex('+repr(raw.hex())+'));sys.exit('+str(rc)+')'
        return subprocess.Popen((sys.executable,'-I','-B','-S','-c',code),**kwargs)
    return local_only


def test_bounded_exchange_typed_remote_exit_and_refuses_ambiguous_wire():
    wire=canonical(host.host_hold('DOCKER_BOUNDARY_BEFORE'))
    rc,raw=transport._bounded_exchange(_fixed_argv(),b'synthetic',_popen=_popen_local_exit(wire,2))
    assert rc==2 and transport.decode_wire(raw,rc)['stage']=='DOCKER_BOUNDARY_BEFORE'
    for outbound,rc,stage in ((wire,255,'REMOTE_EXIT'),(b'',2,'REMOTE_OUTPUT'),(b'x'*16385,2,'SSH_STDOUT_BOUND')):
        with pytest.raises(transport.TransportHold) as error:
            transport._bounded_exchange(_fixed_argv(),b'synthetic',_popen=_popen_local_exit(outbound,rc))
        assert error.value.stage==stage
    with pytest.raises(transport.TransportHold) as error:
        transport._bounded_exchange(_fixed_argv()[:-1]+('invented arbitrary shell',),b'synthetic',
                                    _popen=lambda *a,**k:pytest.fail('invalid command was launched'))
    assert error.value.stage=='SSH_COMMAND'


def test_exact_payload_uses_immutable_v1_probe_and_identity_and_v2_devnull(tmp_path):
    from scripts import rc6_fci_namespace_admission as admission
    from scripts import rc6_droplet_identity_guard as identity
    from scripts import rc6_current_metadata_devnull as devnull
    paths={transport.ACTOR:Path(host.__file__),transport.DEVNULL:Path(devnull.__file__),
           prior.PROBE:Path(probe.__file__),prior.IDENTITY:Path(identity.__file__)}
    for relative,path in paths.items():
        dest=tmp_path/relative;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(path.read_bytes())
    old={p:prior.digest((tmp_path/p).read_bytes()) for p in (prior.PROBE,prior.IDENTITY)}
    new={p:prior.digest((tmp_path/p).read_bytes()) for p in (transport.ACTOR,transport.DEVNULL)}
    expected={'schema':'rc6.fci-failed-physical-diagnostic-admission.v1','role':admission.ROLE,
              'state':'BLOCKED_RELEASE_PHYSICAL_ONLY','source_sha':admission.SOURCE,'source_tree':admission.TREE,
              'runtime_receipt_sha256':admission.RUNTIME_DIGEST,'original_promotion_run_id':admission.RUN,
              'host_procedure':'BLOQUEADO','integral_audit':'BLOQUEADO','current_runtime_state':'NO_VERIFICADO',
              'release_authority':False,'admission_authority':False,'mutation_authority':False,'automatic_go':False}
    raw=transport._build(tmp_path,old,new,expected,('123456','nyc3'))
    assert raw.endswith(paths[transport.ACTOR].read_bytes()) and len(raw)<prior.MAX_STDIN
    # A self-resealed new helper still cannot cross the fixed actor pin.
    (tmp_path/transport.DEVNULL).write_bytes(b'new unreviewed bytes')
    new[transport.DEVNULL]=prior.digest((tmp_path/transport.DEVNULL).read_bytes())
    with pytest.raises(transport.TransportHold):transport._build(tmp_path,old,new,expected,('123456','nyc3'))
