"""Fixed one-shot workflow launcher; no general command or arbitrary args."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

from scripts import rc6_fci_namespace_authority as authority
from scripts import rc6_workflow_authority_guard as guard


def canonical(x):return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def need(ok):
    if not ok:raise ValueError('FCI_NAMESPACE_WORKFLOW_UNVERIFIED')


def runner_temp():
    p=Path(os.environ['RUNNER_TEMP'])
    need(p.is_absolute() and p.is_dir() and p.resolve(strict=True)==p)
    return p


def write_private(p,raw):
    need(0<len(raw)<=32768)
    fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    with os.fdopen(fd,'wb') as f:f.write(raw)


def read_private(p):
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    with os.fdopen(fd,'rb') as f:
        m=os.fstat(f.fileno())
        need(stat.S_ISREG(m.st_mode) and m.st_uid==os.getuid() and stat.S_IMODE(m.st_mode)==0o600
             and m.st_nlink==1 and 0<m.st_size<=32768)
        raw=f.read(32769);need(len(raw)==m.st_size)
    named=p.lstat();need((named.st_dev,named.st_ino,named.st_size)==(m.st_dev,m.st_ino,m.st_size))
    x=json.loads(raw,object_pairs_hook=guard._json_map)
    need(raw==canonical(x))
    return x


def row_for(repo):
    guard.verify(repo)
    manifest=json.loads((repo/'ops/policy/retired-workflows.json').read_bytes(),object_pairs_hook=guard._json_map)
    row=manifest[authority.REVISION]
    authority.validate_row(row,expected_revision_sha256=guard.FCI_NAMESPACE_REVISION_SHA256)
    return row


def main(argv):
    try:
        need(argv in (['admit'],['refresh'],['observe']))
        mode=argv[0];repo=Path.cwd().resolve()
        need(repo.name=='.rc6-fci-control')
        row=row_for(repo);temp=runner_temp();proof_path=temp/'rc6-fci-private-admission.json'
        if mode in ('admit','refresh'):
            from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
            phase='admit' if mode=='admit' else 'observe'
            proof,expected=authority.authenticate(client=GitHubReadOnlyREST(os.environ['GITHUB_TOKEN']),
                control_repository=repo,historical_repository=repo.parent/'.rc6-fci-historical',
                row=row,expected_revision_sha256=guard.FCI_NAMESPACE_REVISION_SHA256,phase=phase)
            digest=hashlib.sha256(canonical(proof)).hexdigest()
            if mode=='admit':
                with open(os.environ['GITHUB_OUTPUT'],'a',encoding='ascii') as f:f.write('proof='+digest+'\n')
            else:
                need(os.environ['RC6_FCI_ADMIT_PROOF']==digest)
                write_private(proof_path,canonical({'proof':proof,'expected':expected}))
            return 0
        need(not os.environ.get('GITHUB_TOKEN'))
        from scripts.rc6_fci_namespace_transport import acquire
        pending=read_private(proof_path);need(type(pending) is dict and set(pending)=={'proof','expected'})
        # Remove the runner-local private lease material before attempting the
        # sole SSH operation; failure cannot reuse an old snapshot.
        proof_path.unlink()
        receipt=acquire(control_repository=repo,row=row,expected=pending['expected'],proof=pending['proof'],
                        env={k:os.environ[k] for k in authority.HOST_ALIASES})
        write_private(temp/'rc6-fci-namespace.json',canonical(receipt))
        return 0
    except BaseException:
        # No private context, stack trace, secret value or raw SSH output.
        print('FCI_NAMESPACE_DIAGNOSTIC=HOLD')
        return 2


if __name__=='__main__':raise SystemExit(main(sys.argv[1:]))
