"""Staged read-only security precheck for a future protected-main Actions job.

Inactive: this module does not create or authorize a workflow and never emits
SECURITY_PRECHECK (the credential-rotation phase receipt). The future reviewed
job must independently authenticate owner, protected branch/environment, active
mutex, historical credential-route freeze, and provider identity evidence;
then supply their digest-bound approval through a separately protected pin,
not dispatch input or candidate artifacts. Matching here is NOT authentication
of those external facts. Every CLI exit is HOLD, even when the sanitized guest
observation matches. No guest access other than metadata and the conventional
plain-key inventory, and no enrollment/revocation/secret API operations.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import subprocess
import stat
import tempfile

from scripts import porota_actions_host as transport
from scripts import rc6_host_credential_rotation as rotation
from scripts import rc6_rotation_guest_inventory as guest
from scripts.rc6_genesis_launcher_authority import host_identity_sha256

REPOSITORY = rotation.REPO
REPOSITORY_ID = '1338680554'
WORKFLOW_PATH = '.github/workflows/rc6-security-credential-rotation-precheck.yml'
WORKFLOW_REF = REPOSITORY + '/' + WORKFLOW_PATH + '@refs/heads/main'
APPROVAL_SCHEMA = 'rc6.rotation.security-readonly-approval.v1'
OBSERVATION_SCHEMA = 'rc6.rotation.security-readonly-observation.v1'
EXTERNAL_EVIDENCE = frozenset({'protected_main', 'production_main_only', 'owner_exclusive_lease',
    'actions_mutex_active', 'legacy_routes_frozen_and_quiescent', 'prior_host_sessions_closed',
    'provider_target_and_host_pins', 'owner_approved_read_only_scope', 'legacy_key_source_and_fingerprint'})
HOLD = 79
MAX_APPROVAL = 16 * 1024
canonical_digest = rotation.canonical_digest
ROOT = Path(__file__).resolve().parent.parent


class PrecheckHold(ValueError):
    pass


def require(ok):
    if not ok:
        raise PrecheckHold('SECURITY_READONLY_PRECHECK_UNVERIFIED')


def check_approval(req, env, now):
    rotation.exact_keys(req, {'schema','repository','operation','owner_issue','owner_id','owner_lease_comment',
                            'main_sha','main_tree_sha','workflow_sha256','run_id','run_attempt','host_identity_sha256',
                            'legacy_key_fingerprint_sha256','mutex_group','cancel_in_progress','issued_at_utc',
                            'expires_at_utc','evidence'})
    require(req['schema'] == APPROVAL_SCHEMA and req['repository'] == REPOSITORY
            and req['operation'] == 'READ_ONLY_LEGACY_KEY_PRECHECK' and type(req['owner_issue']) is int
            and req['owner_issue'] == 980 and type(req['owner_id']) is int and req['owner_id'] == 151845499
            and rotation.positive(req['owner_lease_comment']) and rotation.positive(req['run_id'])
            and type(req['run_attempt']) is int and req['run_attempt'] == 1
            and req['mutex_group'] == 'rc6-unified-paper-deploy' and req['cancel_in_progress'] is False
            and all(rotation.hex_digest(req[k],rotation.HEX40) for k in ('main_sha','main_tree_sha'))
            and all(rotation.hex_digest(req[k]) for k in ('workflow_sha256','host_identity_sha256','legacy_key_fingerprint_sha256')))
    rotation.exact_keys(req['evidence'],EXTERNAL_EVIDENCE)
    require(all(rotation.hex_digest(x) for x in req['evidence'].values())
            and len(set(req['evidence'].values())) == len(EXTERNAL_EVIDENCE))
    # The pin is a distinct protected source. No CLI parameter or fallback.
    require(env.get('RC6_SECURITY_PRECHECK_APPROVAL_SHA256') == canonical_digest(req))
    issued,expires = rotation.timestamp(req['issued_at_utc']),rotation.timestamp(req['expires_at_utc'])
    require(issued <= now < expires and 0 < (expires-issued).total_seconds() <= 600)
    expected = {'GITHUB_ACTIONS':'true','GITHUB_REPOSITORY':REPOSITORY,'GITHUB_REPOSITORY_ID':REPOSITORY_ID,
                'GITHUB_ACTOR_ID':str(req['owner_id']),'GITHUB_TRIGGERING_ACTOR':'mbalbo2023',
                'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_REF':'refs/heads/main','GITHUB_REF_PROTECTED':'true',
                'RUNNER_ENVIRONMENT':'github-hosted','GITHUB_WORKFLOW_REF':WORKFLOW_REF,'GITHUB_SHA':req['main_sha'],
                'GITHUB_WORKFLOW_SHA':req['main_sha'],'GITHUB_RUN_ID':str(req['run_id']),
                'GITHUB_RUN_ATTEMPT':str(req['run_attempt'])}
    require(all(env.get(k) == v for k,v in expected.items()))


def _git(*args):
    process = subprocess.run(['/usr/bin/git',*args],cwd=ROOT,stdin=subprocess.DEVNULL,capture_output=True,
                             timeout=10,env={'PATH':'/usr/bin:/bin','LC_ALL':'C','GIT_CONFIG_NOSYSTEM':'1',
                                             'GIT_CONFIG_GLOBAL':'/dev/null'})
    require(process.returncode == 0 and len(process.stdout) <= 128*1024)
    return process.stdout


def verify_checkout(req):
    require(_git('rev-parse','HEAD') == (req['main_sha']+'\n').encode()
            and _git('rev-parse','HEAD^{tree}') == (req['main_tree_sha']+'\n').encode()
            and _git('status','--porcelain','--untracked-files=all') == b'')
    workflow = _git('show','HEAD:'+WORKFLOW_PATH)
    require(hashlib.sha256(workflow).hexdigest() == req['workflow_sha256'])
    # No candidate checkout or workflow file supplied by a dispatch caller.
    require((ROOT/WORKFLOW_PATH).is_file() and not (ROOT/WORKFLOW_PATH).is_symlink()
            and (ROOT/WORKFLOW_PATH).read_bytes() == workflow)


def guest_payload():
    # No remote import, installation or writable staging. Execute exactly the
    # reviewed stdlib sources under isolated Python using the existing identity
    # read again on this command (connection() performs its own first probe).
    identity = (ROOT/'scripts/rc6_droplet_identity_guard.py').read_bytes()
    inventory = (ROOT/'scripts/rc6_rotation_guest_inventory.py').read_bytes()
    return ("import json,sys,types\n"
            "identity=types.ModuleType('rc6_identity')\n"
            "inventory=types.ModuleType('rc6_inventory')\n"
            f"exec(compile({identity!r},'<identity>','exec'),identity.__dict__)\n"
            f"exec(compile({inventory!r},'<inventory>','exec'),inventory.__dict__)\n"
            "try:\n"
            " print(json.dumps(inventory.observe(identity,*sys.argv[1:]),sort_keys=True,allow_nan=False))\n"
            "except Exception:\n"
            " sys.exit(79)\n").encode('ascii')



def observe_legacy_provider_binding(provider, trusted_provider_sha256, env):
    """Local-only phase zero: match private-key and endpoint material to provider pins.

    The protected Actions caller must independently obtain/authenticate the
    provider pins and scope this call. This does not authenticate the caller,
    inspect a guest, prove host keys from the provider, or authorize a later
    credential operation. In particular a provider-registered public key is
    not an effective authorized_keys record. No raw credential leaves this
    function; only fixed errors or a limited digest-only HOLD result.
    """
    try:
        rotation.exact_keys(provider, {'schema','droplet_id','region','public_ipv4_sha256',
                                      'provider_key_id','provider_key_fingerprint_sha256'})
        require(provider['schema'] == 'rc6.rotation.provider-pin.v1'
                and rotation.positive(provider['droplet_id']) and rotation.positive(provider['provider_key_id'])
                and all(rotation.hex_digest(provider[k]) for k in ('public_ipv4_sha256','provider_key_fingerprint_sha256'))
                and rotation.hex_digest(trusted_provider_sha256)
                and canonical_digest(provider) == trusted_provider_sha256)
        host, user, private_key, _ = transport.connection_values(env)
        require(str(ipaddress.IPv4Address(host)) == host and user == 'porotaadmin'
                and hashlib.sha256(host.encode('ascii')).hexdigest() == provider['public_ipv4_sha256']
                and env.get('RC6_EXPECTED_DO_ID') == str(provider['droplet_id'])
                and env.get('RC6_EXPECTED_DO_REGION') == provider['region'])
        from scripts.rc6_droplet_identity_guard import validate_expected_identity
        validate_expected_identity(env['RC6_EXPECTED_DO_ID'], env['RC6_EXPECTED_DO_REGION'])
        target = host_identity_sha256(env)
        with tempfile.TemporaryDirectory(prefix='rc6-local-provider-binding-') as scratch:
            root = Path(scratch); info = root.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o700)
            path = root / 'key'
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w', encoding='ascii') as stream:
                stream.write(private_key.rstrip()+'\n')
            # Derive the public key from usable *private* material rather than
            # accepting a supplied public-only key with the same fingerprint.
            proc = subprocess.run(['/usr/bin/ssh-keygen','-y','-P','','-f',str(path)],
                                  stdin=subprocess.DEVNULL,capture_output=True,timeout=10,
                                  env={'PATH':'/usr/bin:/bin','LC_ALL':'C','HOME':str(root)})
            require(proc.returncode == 0 and type(proc.stdout) is bytes
                    and 0 < len(proc.stdout) <= 8192 and proc.stdout.startswith(b'ssh-ed25519 '))
            rows = guest.parse_authorized_keys(proc.stdout)
            require(len(rows) == 1 and rows[0]['fingerprint_sha256'] == provider['provider_key_fingerprint_sha256'])
        return {'schema':'rc6.rotation.local-provider-binding.v1','state':'LOCAL_BINDING_MATCHED_HOLD',
                'provider_pin_sha256':trusted_provider_sha256,'host_identity_sha256':target,
                'key_fingerprint_sha256':provider['provider_key_fingerprint_sha256'],
                'effective_host_identity':'NO_VERIFICADO','guest_authorization':'NO_VERIFICADO',
                'external_authority_authenticated':False,'rotation_authority':False,
                'release_authority':False,'automatic_go':False}
    except Exception:
        # Never propagate parser/subprocess exceptions that may embed input.
        raise PrecheckHold('SECURITY_LOCAL_PROVIDER_BINDING_UNVERIFIED') from None


def run_precheck(req, env, *, now=None):
    """Observe only, after prerequisites supplied; never grant external authority."""
    try:
        clock = lambda: datetime.now(timezone.utc) if now is None else now
        check_approval(req,env,clock())
        verify_checkout(req)
        target = host_identity_sha256(env)
        require(target == req['host_identity_sha256'])
        check_approval(req,env,clock())
        with transport.connection(env,expected_key_fingerprint=req['legacy_key_fingerprint_sha256']) as (ssh,_,_):
            # Strict SSH accepted the locally fingerprinted sole key; the
            # conventional authorization record must independently match it.
            response = transport.ssh_run(ssh,['/usr/bin/python3','-I','-B','-',
                                             env['RC6_EXPECTED_DO_ID'],env['RC6_EXPECTED_DO_REGION']],
                                         data=guest_payload(),timeout=20)
            require(response.returncode == 0 and type(response.stdout) is bytes and 0 < len(response.stdout) <= 32768)
            host = transport.decode_receipt(response.stdout)
        observed = clock()
        check_approval(req,env,observed)
        rotation.exact_keys(host,{'schema','host_account','host_account_uid','authorized_keys_file_sha256','authorizations'})
        require(host['schema'] == guest.SCHEMA and host['host_account'] == 'porotaadmin'
                and type(host['host_account_uid']) is int and host['host_account_uid'] == 1000
                and rotation.hex_digest(host['authorized_keys_file_sha256']))
        rows = rotation.inventory(host['authorizations'])
        require(sum(r['fingerprint_sha256'] == req['legacy_key_fingerprint_sha256'] for r in rows) == 1)
        # Never publish raw stdout/stderr, paths, public/private keys, metadata
        # selectors or any external evidence content; only the reviewed digest schema.
        return {'schema':OBSERVATION_SCHEMA,'state':'READ_ONLY_OBSERVATION_MATCHED_HOLD',
                'approval_sha256':canonical_digest(req),'target_sha256':target,'host':host,
                'observed_at_utc':observed.strftime('%Y-%m-%dT%H:%M:%SZ'),
                'legacy_key_fingerprint_sha256':req['legacy_key_fingerprint_sha256'],
                'main_sha':req['main_sha'],'main_tree_sha':req['main_tree_sha'],'workflow_sha256':req['workflow_sha256'],
                'run_id':req['run_id'],'run_attempt':req['run_attempt'],'owner_lease_comment':req['owner_lease_comment'],
                'effective_sshd_policy':'NO_VERIFICADO','cross_account_key_exclusivity':'NO_VERIFICADO',
                'prior_sessions':'NO_VERIFICADO','external_authority_authenticated':False,
                'rotation_receipt':False,'mutation_authority':False,'automatic_go':False,'release_authority':False}
    except Exception:
        raise PrecheckHold('SECURITY_READONLY_PRECHECK_UNVERIFIED') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--approval',required=True,type=Path)
    args = parser.parse_args(argv)
    try:
        with args.approval.open('rb') as stream:
            raw = stream.read(MAX_APPROVAL+1)
        require(0 < len(raw) <= MAX_APPROVAL)
        req = transport.decode_receipt(raw)
        print(json.dumps(run_precheck(req,os.environ),sort_keys=True,allow_nan=False))
    except Exception:
        print(json.dumps({'schema':OBSERVATION_SCHEMA,'state':'BLOQUEADO','reason':'SECURITY_READONLY_PRECHECK_UNVERIFIED',
                          'external_authority_authenticated':False,'rotation_receipt':False,'mutation_authority':False,
                          'release_authority':False,'automatic_go':False},sort_keys=True))
    return HOLD


if __name__ == '__main__':
    raise SystemExit(main())
