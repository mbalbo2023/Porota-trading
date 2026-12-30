"""No remote actions: synthetic exact namespace/pins/transport failures."""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import subprocess

import pytest
import yaml

from scripts import rc6_fci_namespace_probe as p
from scripts import rc6_fci_namespace_authority as a
from scripts import rc6_fci_namespace_admission as admission
from scripts import rc6_fci_namespace_transport as transport
from scripts import rc6_fci_namespace_host as actor


def test_legacy_presence_dangling_links_no_payload_read(tmp_path,monkeypatch):
    (tmp_path/p.LEGACY_FILES[0]).symlink_to(tmp_path/'missing')
    (tmp_path/p.FILES[0]).write_bytes(b'PRIVATE_NOT_RETURNED')
    item={'Config':{'Env':[p.LEGACY_ENV[0]+'=SECRET_NEVER_OUT', p.CACHE_ENV+'=/private/'+p.LEGACY_FILES[0]]}}
    def deny(*args,**kwargs):raise AssertionError('content opened')
    monkeypatch.setattr(Path,'open',deny)
    result=p.capture(tmp_path,1000,item)
    assert result['files'][p.LEGACY_FILES[0]]['kind']=='SYMLINK'
    assert result['possible_writer_root_blockers']==['IOL_OBSERVATION_RETIRED_CONFIGURATION',
        'IOL_OBSERVATION_WRITER_CACHE_CONFLICT_OR_RETIRED_PATH','IOL_OBSERVATION_CUSTODY_REQUIRED']
    assert 'SECRET_NEVER_OUT' not in repr(result) and '/private/' not in repr(result)
    assert result['effective_fci_failure_cause']=='NO_VERIFICADO' and result['writes']==result['content_reads']==0


@pytest.mark.parametrize('env',[
    ['X=1','X=2'],['X=1','BAD'],['X=1\x00'],[None]
])
def test_malformed_environment_rejected(env):
    with pytest.raises(p.Hold):p._config({'Config':{'Env':env}})


def test_canonical_metadata_no_guess(tmp_path):
    (tmp_path/p.FILES[2]).mkdir()
    result=p.capture(tmp_path,1000,{'Config':{'Env':[]}})
    assert len(result['files'])==8 and result['possible_writer_root_blockers']==['IOL_OBSERVATION_CANONICAL_PATH_UNSAFE']
    assert result['effective_fci_failure_cause']=='NO_VERIFICADO' and result['automatic_go'] is False


def test_root_symlink_denied(tmp_path):
    real=tmp_path/'real';real.mkdir();alias=tmp_path/'alias';alias.symlink_to(real)
    with pytest.raises(p.Hold):p.capture(alias,1000,{'Config':{'Env':[]}})


def synthetic_row():
    return {'schema':a.SCHEMA,'role':a.ROLE,'source_stage':'CONFIGURED_MAIN','provenance_mode':'GITHUB_MANAGED_V1',
            'previous_revision_sha256':a.PREVIOUS,'previous_schedule_revision_sha256':a.PREVIOUS_SCHEDULE,'workflow':a.WORKFLOW,'original':deepcopy(a.ORIGINAL),
            'expected_pause_sha256':'f'*64,'files_sha256':dict.fromkeys(a.SOURCE_FILES,'7'*64),
            'prior_files_sha256':a.PRIOR_FILES.copy(),'one_shot':True,'first_attempt_only':True,**dict.fromkeys(a.FALSE_FIELDS,False)}


@pytest.mark.parametrize('field,value',[
    ('refresh_authority',True),('archive_authority',True),('server_enforced_read_only',True),
    ('one_shot',False),('first_attempt_only',False),('role','GENERAL_HOST'),('original',{}),
    ('source_stage','SOURCE_BRIDGE_HOLD'),('previous_revision_sha256','0'*64)
])
def test_resealed_weak_row_rejected(field,value):
    row=synthetic_row();row[field]=value
    with pytest.raises(a.Hold):a.validate_row(row,expected_revision_sha256=a.digest_row(row))


def test_absent_independent_pin_and_exact_predecessor_fixture_chain():
    row=synthetic_row()
    with pytest.raises(a.Hold):a.validate_row(row,expected_revision_sha256=None)
    manifest={a.REVISION:row};old={**a.PRIOR_FILES,'other':'8'*64}
    expected=dict.fromkeys(a.PRIOR_FILES,'7'*64);expected['other']='8'*64
    assert a.effective_fixture_pins(manifest,old,expected_revision_sha256=a.digest_row(row),managed_stage=True)==expected
    with pytest.raises(a.Hold):a.effective_fixture_pins(manifest,old,expected_revision_sha256=a.digest_row(row),managed_stage=False)


def test_workflow_exact_no_arbitrary_input_and_no_secrets_early():
    doc=a.expected_workflow()
    assert doc['on']=={'workflow_dispatch':{}}
    assert doc['concurrency']=={'group':'rc6-unified-paper-deploy','cancel-in-progress':False}
    for step in doc['jobs']['admit']['steps']:assert 'secrets.' not in repr(step)
    host=doc['jobs']['observe']['steps'][5]
    assert set(host['env'])==set(a.HOST_ALIASES)
    assert 'GITHUB_TOKEN' not in host['env']
    root=Path(__file__).resolve().parents[1]
    assert yaml.safe_load((root/a.WORKFLOW).read_text())==doc


def test_any_new_workflow_denied_without_review(tmp_path):
    path=tmp_path/a.WORKFLOW; path.parent.mkdir(parents=True);path.write_text('x')
    with pytest.raises(a.Hold):a.catalog_extension(tmp_path,{},expected_revision_sha256=None,managed_stage=True,yaml_load=None)


def test_transport_no_scp_no_tty_forward_and_exact_command():
    with transport._ssh_command('synthetic.local','porotaadmin','synthetic-key','synthetic-known-host') as argv:
        assert argv[0]=='/usr/bin/ssh'
        assert 'ClearAllForwardings=yes' in argv and 'RequestTTY=no' in argv
        assert 'scp' not in ' '.join(argv) and argv[-1].endswith('/usr/bin/python3 -I -B -S -')
        with pytest.raises(transport.TransportHold):transport._bounded_exchange((*argv[:-1],'arbitrary'),b'fake')
        class Forbidden:
            def __init__(self,*args,**kwargs):raise AssertionError('SSH invoked for invalid stdin')
        with pytest.raises(transport.TransportHold):transport._bounded_exchange(argv,b'x'*(transport.MAX_STDIN+1),_popen=Forbidden)


def test_docker_command_allowlist(monkeypatch):
    monkeypatch.setattr(actor,'_SOCKET','unix:///fixed');monkeypatch.setattr(actor,'_EXPECTED_ROLES',{'observer':'a'*64,'dashboard':'b'*64})
    monkeypatch.setattr(actor,'_PAUSE_PROBE','fixed')
    prefix=('/usr/bin/docker','--host','unix:///fixed')
    assert actor.exact_docker_argv(prefix+('container','inspect','a'*64))
    assert actor.exact_docker_argv(prefix+('container','exec','a'*64,'/usr/bin/timeout','--signal=TERM','--kill-after=2s','12s','python','-B','-c','fixed'))
    for tail in (('container','inspect','c'*64),('container','exec','a'*64,'sh'),('container','restart','a'*64),('container','exec','-i','b'*64,'python','-')):
        assert not actor.exact_docker_argv(prefix+tail)


@pytest.mark.parametrize('event,args',[('open',('/bad','w',1)),('os.rename',()),('os.chmod',()),('socket.connect',()),('sqlite3.connect',('/bad',)),('subprocess.Popen',('sh',('sh',),'/ ',{}))])
def test_actor_denies_write_mutation_arbitrary_exec(event,args):
    with pytest.raises(actor.Hold):actor.readonly_hook(event,args)


def test_exact_failed_zip_pin_refuses_any_other_bytes():
    with pytest.raises(admission.Hold):admission.archive(b'not the original')
    with pytest.raises(admission.Hold):admission.verified_failure(b'forged',b'other',expected_pause_sha256='f'*64)


def test_qualified_wire_strict_fields(tmp_path):
    r=p.capture(tmp_path,1000,{'Config':{'Env':[]}})
    wire={'schema':'rc6.fci-diagnostic-host-wire.v1','original_promotion_run_id':admission.RUN,'runtime_receipt_sha256':admission.RUNTIME_DIGEST,
          'source_sha':admission.SOURCE,'source_tree':admission.TREE,'historical_host_procedure':'BLOQUEADO',
          'current_binding':'OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE','physical_sidecar_changes':'NO_VERIFICADO',
          'server_enforced_read_only':False,'real_orders_sent':0,'refresh_authority':False,'archive_authority':False,
          'mutation_authority':False,'automatic_go':False,'receipt':r}
    assert transport.decode_wire(json.dumps(wire).encode())==wire
    for field,value in [('server_enforced_read_only',True),('real_orders_sent',False),('historical_host_procedure','VALIDADO_RUNTIME'),('automatic_go',True)]:
        bad=deepcopy(wire);bad[field]=value
        with pytest.raises(transport.TransportHold):transport.decode_wire(json.dumps(bad).encode())
    bad=deepcopy(wire);bad['receipt']['possible_writer_root_blockers']=['IOL_OBSERVATION_CUSTODY_REQUIRED']
    with pytest.raises(transport.TransportHold):transport.decode_wire(json.dumps(bad).encode())
