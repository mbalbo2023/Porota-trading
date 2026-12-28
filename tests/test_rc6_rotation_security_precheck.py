"""Offline staged precheck: synthetic public blobs and metadata, never credentials."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import base64
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import rc6_rotation_guest_inventory as guest
from scripts import rc6_rotation_security_precheck as pre
from scripts import porota_actions_host as transport


def sha(raw):
    return hashlib.sha256(raw if isinstance(raw, bytes) else raw.encode()).hexdigest()


def public_line(seed=b'X'):
    kind = b'ssh-ed25519'
    blob = b'\x00\x00\x00\x0b' + kind + b'\x00\x00\x00\x20' + seed * 32
    return kind + b' ' + base64.b64encode(blob) + b' synthetic-comment\n', sha(blob)


def test_inventory_exact_record_digests_and_duplicate_rejection():
    old, fp = public_line()
    other, fp2 = public_line(b'Y')
    result = guest.parse_authorized_keys(b'# ignored comment\n'+old+other)
    assert result == sorted([{'fingerprint_sha256':fp,'authorization_record_sha256':sha(old)},
                             {'fingerprint_sha256':fp2,'authorization_record_sha256':sha(other)}],
                            key=lambda row: row['fingerprint_sha256'])
    for raw in (old+old, b'command="echo test" '+old, b'garbage\n', old[:-1], b'\x00'+old,
                b'Z' * (guest.MAX_FILE + 1), b'# no records\n'):
        with pytest.raises(guest.GuestHold):
            guest.parse_authorized_keys(raw)


def test_safe_file_open_rejects_symlink_permissions_and_hardlink(tmp_path, monkeypatch):
    # Real file operations confined to synthetic test fixtures, not a guest.
    home = tmp_path/'home'; home.mkdir(mode=0o700)
    dot = home/'.ssh'; dot.mkdir(mode=0o700)
    p = dot/'authorized_keys'; p.write_bytes(public_line()[0]); p.chmod(0o600)
    import os
    # Patch only the traversal opener to start at a real private fixture,
    # without relying on ownership or permissions of ambient /tmp parents.
    monkeypatch.setattr(guest, '_open_home', lambda *_: os.open(home, os.O_RDONLY|os.O_DIRECTORY))
    assert guest.read_authorized_keys(str(home), os.getuid()) == public_line()[0]
    p.chmod(0o644)
    with pytest.raises(guest.GuestHold): guest.read_authorized_keys(str(home), os.getuid())
    p.chmod(0o600); p.rename(dot/'real'); p.symlink_to(dot/'real')
    with pytest.raises(guest.GuestHold): guest.read_authorized_keys(str(home), os.getuid())
    p.unlink(); (dot/'real').rename(p); os.link(p, dot/'copy')
    with pytest.raises(guest.GuestHold): guest.read_authorized_keys(str(home), os.getuid())


def fixture():
    line, fp = public_line()
    evidence = {name:sha(name) for name in pre.EXTERNAL_EVIDENCE}
    req = {'schema':pre.APPROVAL_SCHEMA,'repository':pre.REPOSITORY,'operation':'READ_ONLY_LEGACY_KEY_PRECHECK',
           'owner_issue':980,'owner_id':151845499,'owner_lease_comment':123,'main_sha':'a'*40,'main_tree_sha':'b'*40,
           'workflow_sha256':sha('workflow'),'run_id':555,'run_attempt':1,'host_identity_sha256':sha('target'),
           'legacy_key_fingerprint_sha256':fp,'mutex_group':'rc6-unified-paper-deploy','cancel_in_progress':False,
           'issued_at_utc':'2026-12-27T19:00:00Z','expires_at_utc':'2026-12-27T19:10:00Z','evidence':evidence}
    env = {'GITHUB_ACTIONS':'true','GITHUB_REPOSITORY':pre.REPOSITORY,'GITHUB_REPOSITORY_ID':pre.REPOSITORY_ID,
           'GITHUB_ACTOR_ID':'151845499','GITHUB_TRIGGERING_ACTOR':'mbalbo2023','GITHUB_EVENT_NAME':'workflow_dispatch',
           'GITHUB_REF':'refs/heads/main','GITHUB_REF_PROTECTED':'true','RUNNER_ENVIRONMENT':'github-hosted',
           'GITHUB_WORKFLOW_REF':pre.WORKFLOW_REF,'GITHUB_SHA':'a'*40,'GITHUB_WORKFLOW_SHA':'a'*40,
           'GITHUB_RUN_ID':'555','GITHUB_RUN_ATTEMPT':'1','RC6_SECURITY_PRECHECK_APPROVAL_SHA256':pre.canonical_digest(req),
           'RC6_EXPECTED_DO_ID':'123456789','RC6_EXPECTED_DO_REGION':'lab9'}
    at=datetime(2026,12,27,19,5,tzinfo=timezone.utc)
    remote = {'schema':guest.SCHEMA,'host_account':'porotaadmin','host_account_uid':1000,
              'authorized_keys_file_sha256':sha(line),'authorizations':guest.parse_authorized_keys(line)}
    return req,env,at,remote


def test_missing_or_altered_prerequisite_never_opens_transport(monkeypatch):
    req,env,at,_=fixture(); fake=Mock(); monkeypatch.setattr(transport,'connection',fake)
    for field in pre.EXTERNAL_EVIDENCE:
        altered=deepcopy(req); del altered['evidence'][field]
        with pytest.raises(pre.PrecheckHold): pre.run_precheck(altered,env|{'RC6_SECURITY_PRECHECK_APPROVAL_SHA256':pre.canonical_digest(altered)},now=at)
    for changed in ({'GITHUB_REF_PROTECTED':'false'},{'RUNNER_ENVIRONMENT':'self-hosted'}, {'GITHUB_RUN_ATTEMPT':'2'},
                    {'RC6_SECURITY_PRECHECK_APPROVAL_SHA256':''}):
        with pytest.raises(pre.PrecheckHold): pre.run_precheck(req,env|changed,now=at)
    with pytest.raises(pre.PrecheckHold): pre.run_precheck(req,env,now=datetime(2026,12,27,19,11,tzinfo=timezone.utc))
    fake.assert_not_called()


def test_exact_read_only_precheck_produces_metadata_not_a_rotation_receipt(monkeypatch):
    req,env,at,remote=fixture()
    monkeypatch.setattr(pre,'verify_checkout',lambda *_:None)
    monkeypatch.setattr(pre,'host_identity_sha256',lambda *_:req['host_identity_sha256'])
    opened=[]
    @contextmanager
    def conn(actual,*,expected_key_fingerprint):
        assert actual is env; assert expected_key_fingerprint==req['legacy_key_fingerprint_sha256']
        opened.append(True); yield ['synthetic-ssh'],None,None
    monkeypatch.setattr(transport,'connection',conn)
    runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=json.dumps(remote).encode(),stderr=b'private synthetic stderr'))
    monkeypatch.setattr(transport,'ssh_run',runner)
    receipt=pre.run_precheck(req,env,now=at)
    assert opened and runner.call_count==1
    assert runner.call_args.args[1][:4]==['/usr/bin/python3','-I','-B','-']
    assert receipt['state']=='READ_ONLY_OBSERVATION_MATCHED_HOLD'
    assert receipt['host']==remote and receipt['target_sha256']==req['host_identity_sha256']
    assert receipt['effective_sshd_policy']=='NO_VERIFICADO' and receipt['prior_sessions']=='NO_VERIFICADO'
    assert receipt['external_authority_authenticated'] is False and receipt['mutation_authority'] is False
    assert 'private synthetic' not in json.dumps(receipt) and env['RC6_EXPECTED_DO_ID'] not in json.dumps(receipt)
    remote['authorizations'][0]['fingerprint_sha256']=sha('different')
    runner.return_value=SimpleNamespace(returncode=0,stdout=json.dumps(remote).encode(),stderr=b'')
    with pytest.raises(pre.PrecheckHold): pre.run_precheck(req,env,now=at)


def test_strict_fingerprint_check_precedes_identity_ssh(monkeypatch):
    _,env,_,_=fixture(); env.update(DO_HOST='fixture.invalid',DO_USER='porotaadmin',DO_SSH_KEY='synthetic',DO_KNOWN_HOSTS='synthetic')
    mocked=Mock(); monkeypatch.setattr(transport,'ssh_run',mocked)
    runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=b'256 SHA256:'+base64.b64encode(b'X'*32).rstrip(b'=')+b' synthetic (ED25519)\n',stderr=b''))
    monkeypatch.setattr(transport.subprocess,'run',runner)
    with pytest.raises(ValueError,match='SSH_KEY_FINGERPRINT_MISMATCH'):
        with transport.connection(env,expected_key_fingerprint='a'*64): pass
    mocked.assert_not_called()


def test_identity_checks_precede_any_guest_key_inventory(monkeypatch):
    import pwd
    fake = SimpleNamespace(verify_fixed_account=Mock(side_effect=ValueError('fake account mismatch')),verify=Mock())
    read=Mock(); monkeypatch.setattr(guest,'read_authorized_keys',read)
    with pytest.raises(ValueError): guest.observe(fake,'123456789','lab9')
    fake.verify.assert_not_called(); read.assert_not_called()
    fake.verify_fixed_account.side_effect=None; fake.verify.side_effect=ValueError('fake target mismatch')
    with pytest.raises(ValueError): guest.observe(fake,'123456789','lab9')
    read.assert_not_called()
    fake.verify.side_effect=None; read.return_value=public_line()[0]
    monkeypatch.setattr(pwd,'getpwuid',lambda uid:SimpleNamespace(pw_dir='/synthetic/path',pw_uid=1000))
    got=guest.observe(fake,'123456789','lab9')
    assert got['authorized_keys_file_sha256']==sha(read.return_value)
    assert got['host_account_uid']==1000
    # The wrapper embeds reviewed sources and compiles locally; never execute
    # this wrapper as a guest or connect to the metadata endpoint in tests.
    compile(pre.guest_payload(),'<synthetic-wrapper>','exec')


def test_target_mismatch_never_opens_transport(monkeypatch):
    req,env,at,_=fixture(); monkeypatch.setattr(pre,'verify_checkout',lambda *_:None)
    monkeypatch.setattr(pre,'host_identity_sha256',lambda *_:sha('independent wrong digest'))
    fake=Mock(); monkeypatch.setattr(transport,'connection',fake)
    with pytest.raises(pre.PrecheckHold): pre.run_precheck(req,env,now=at)
    fake.assert_not_called()


def test_exact_checkout_and_reviewed_workflow_bytes(tmp_path,monkeypatch):
    req,_,_,_=fixture()
    workflow=tmp_path/pre.WORKFLOW_PATH; workflow.parent.mkdir(parents=True)
    workflow.write_bytes(b'workflow')
    monkeypatch.setattr(pre,'ROOT',tmp_path)
    values={('rev-parse','HEAD'):b'a'*40+b'\n',('rev-parse','HEAD^{tree}'):b'b'*40+b'\n',
            ('status','--porcelain','--untracked-files=all'):b'',('show','HEAD:'+pre.WORKFLOW_PATH):b'workflow'}
    monkeypatch.setattr(pre,'_git',lambda *a:values[a])
    pre.verify_checkout(req)
    workflow.write_bytes(b'different')
    with pytest.raises(pre.PrecheckHold): pre.verify_checkout(req)
    workflow.write_bytes(b'workflow'); values[('status','--porcelain','--untracked-files=all')]=b' M trust.py\n'
    with pytest.raises(pre.PrecheckHold): pre.verify_checkout(req)


def test_cli_never_grants_go_and_suppresses_untrusted_exception(tmp_path,monkeypatch,capsys):
    req,_,_,_=fixture(); p=tmp_path/'approval.json'; p.write_text(json.dumps(req))
    monkeypatch.setattr(pre,'run_precheck',Mock(side_effect=ValueError('synthetic private exception detail')))
    assert pre.main(['--approval',str(p)])==79
    result=json.loads(capsys.readouterr().out)
    assert result['state']=='BLOQUEADO' and result['automatic_go'] is False and result['mutation_authority'] is False
    assert 'synthetic' not in json.dumps(result)
    monkeypatch.setattr(pre,'run_precheck',Mock(return_value={'state':'READ_ONLY_OBSERVATION_MATCHED_HOLD'}))
    assert pre.main(['--approval',str(p)])==79
    assert json.loads(capsys.readouterr().out)['state']=='READ_ONLY_OBSERVATION_MATCHED_HOLD'


def test_provider_binding_matches_private_key_without_connecting_or_disclosing(tmp_path, monkeypatch):
    import subprocess
    private = tmp_path / 'synthetic-private'
    subprocess.run(['/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'synthetic-fixture', '-f', str(private)],
                   check=True, stdin=subprocess.DEVNULL, capture_output=True)
    public = private.with_suffix('.pub').read_bytes()
    fingerprint = guest.parse_authorized_keys(public)[0]['fingerprint_sha256']
    host = '192.0.2.8'
    env = {'DO_HOST': host, 'DO_USER': 'porotaadmin', 'DO_SSH_KEY': private.read_text(),
           'DO_KNOWN_HOSTS': host + ' ' + public_line(b'Y')[0].decode(),
           'RC6_EXPECTED_DO_ID': '123456789', 'RC6_EXPECTED_DO_REGION': 'nyc1'}
    provider = {'schema': 'rc6.rotation.provider-pin.v1', 'droplet_id': 123456789, 'region': 'nyc1',
                'public_ipv4_sha256': sha(host), 'provider_key_id': 42, 'provider_key_fingerprint_sha256': fingerprint}
    pin = pre.canonical_digest(provider)
    forbidden = Mock(side_effect=AssertionError('guest transport forbidden'))
    monkeypatch.setattr(transport, 'connection', forbidden)
    result = pre.observe_legacy_provider_binding(provider, pin, env)
    assert result['state'] == 'LOCAL_BINDING_MATCHED_HOLD'
    assert result['provider_pin_sha256'] == pin and result['key_fingerprint_sha256'] == fingerprint
    assert result['host_identity_sha256'] == pre.host_identity_sha256(env)
    assert result['guest_authorization'] == result['effective_host_identity'] == 'NO_VERIFICADO'
    assert result['release_authority'] is result['rotation_authority'] is result['automatic_go'] is False
    assert all(value not in json.dumps(result) for value in (env['DO_HOST'], env['DO_SSH_KEY'], env['DO_KNOWN_HOSTS']))
    variants = [(provider, '0'*64, env), (provider, pin, env | {'DO_HOST': '192.0.2.9'}),
                (provider, pin, env | {'DO_USER': 'root'}), (provider, pin, env | {'RC6_EXPECTED_DO_ID': '123456788'}),
                (provider, pin, env | {'RC6_EXPECTED_DO_REGION': 'nyc2'}),
                (provider, pin, env | {'DO_SSH_KEY': public.decode()}),
                (provider, pin, env | {'DO_SSH_KEY': 'not a key'}), (provider, pin, env | {'DO_KNOWN_HOSTS': 'no host keys'}),
                (provider | {'provider_key_fingerprint_sha256': 'f'*64}, pin, env)]
    wrong = provider | {'provider_key_fingerprint_sha256': 'f'*64}
    variants.append((wrong, pre.canonical_digest(wrong), env))
    for p, digest, e in variants:
        with pytest.raises(pre.PrecheckHold):
            pre.observe_legacy_provider_binding(p, digest, e)
    forbidden.assert_not_called()
