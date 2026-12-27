import json
from pathlib import Path
import subprocess

import pytest
from scripts.rc6_branch_hygiene_readonly import BranchReviewHold, classify, main, strict_json


def git(root, *args):
    return subprocess.check_output(['git','-C',str(root),*args],stderr=subprocess.DEVNULL).decode().strip()


@pytest.fixture
def repo(tmp_path):
    root=tmp_path/'repo'; root.mkdir(); git(root,'init','-b','main'); git(root,'config','user.name','test'); git(root,'config','user.email','test@example.invalid')
    (root/'docs.md').write_text('root'); git(root,'add','.'); git(root,'commit','-m','root'); old=git(root,'rev-parse','HEAD')
    git(root,'switch','-c','other'); (root/'unique').write_text('other'); git(root,'add','.'); git(root,'commit','-m','other'); other=git(root,'rev-parse','HEAD'); git(root,'switch','main')
    (root/'docs.md').write_text('https://github.com/example/repo/tree/old/referenced\nrefs/heads/old/linked\nold/prefix-longer\n'); git(root,'add','.'); git(root,'commit','-m','main'); head=git(root,'rev-parse','HEAD')
    raw=''.join(f'{sha}\trefs/heads/{name}\n' for name,sha in [('main',head),('old/referenced',old),('old/linked',old),('old/prefix',old),('old/free',old),('old/pr-head',old),('old/pr-base',old),('other',other)]).encode()
    prs=[dict(number=2,head='old/pr-head',head_sha=old,base='old/pr-base')]
    return root,raw,prs,head,other,old


def test_ancestry_pr_protection_url_and_reference_prefixes(repo):
    root,raw,prs,head,other,_=repo; summary,rows=classify(root,raw,prs,head,head); by={row['ref']:row for row in rows}
    assert summary['DELETE_SAFE']==0 and summary['main_ancestor_count']==7
    assert by['main']['status']==by['old/pr-head']['status']==by['old/pr-base']['status']=='RETAIN_MAIN_OR_OPEN_PR'
    for ref in ['old/referenced','old/linked','old/prefix']:
        assert by[ref]['status']=='REVIEW_MERGED_WITH_TRACKED_REFERENCE' and by[ref]['tracked_ref_paths']==['docs.md']
    assert by['old/free']['status']=='REVIEW_MERGED_NO_LITERAL_TRACKED_REFERENCE'
    assert by['other']['status']=='REVIEW_NO_LOCAL_ANCESTRY_PROOF'
    # Even a known exact merged ref never receives deletion authority.
    assert all('DELETE' not in row['status'] for row in rows)


@pytest.mark.parametrize('mutation', ['duplicate','main-mismatch','invalid-ref','invalid-sha','pr-mismatch','pr-missing-base','duplicate-pr','candidate-not-commit','grafts'])
def test_incomplete_or_conflicting_evidence_fails_closed(repo,mutation):
    root,raw,prs,head,other,old=repo; candidate=head
    if mutation=='duplicate': raw+=raw.splitlines()[0]+b'\n'
    elif mutation=='main-mismatch': head=old
    elif mutation=='invalid-ref': raw+=f'{old}\trefs/heads/a..b\n'.encode()
    elif mutation=='invalid-sha': raw+=b'not-a-sha\trefs/heads/bad\n'
    elif mutation=='pr-mismatch': prs[0]['head_sha']=other
    elif mutation=='pr-missing-base': prs[0]['base']='missing'
    elif mutation=='duplicate-pr': prs.append(dict(prs[0]))
    elif mutation=='candidate-not-commit': candidate=git(root,'rev-parse','HEAD:docs.md')
    elif mutation=='grafts': (root/'.git/info/grafts').write_text('')
    with pytest.raises(BranchReviewHold): classify(root,raw,prs,head,candidate)


def test_shallow_clone_refused(repo,tmp_path):
    root,raw,prs,head,_,_=repo; clone=tmp_path/'shallow'
    subprocess.run(['git','clone','--depth=1',root.as_uri(),str(clone)],check=True,capture_output=True)
    with pytest.raises(BranchReviewHold,match='SHALLOW_DAG'): classify(clone,raw,prs,head,head)


def test_cli_never_overwrites_prior_report(repo,tmp_path,capsys):
    root,raw,prs,head,_,_=repo; heads=tmp_path/'heads'; heads.write_bytes(raw); open_prs=tmp_path/'prs'; open_prs.write_text(json.dumps(prs)); report=tmp_path/'rows'; report.write_text('custody')
    args=['--repo-root',str(root),'--heads',str(heads),'--open-prs',str(open_prs),'--main',head,'--candidate',head,'--rows',str(report)]
    assert main(args)==2 and report.read_text()=='custody'


def test_pr_snapshot_duplicate_json_key_rejected():
    with pytest.raises(BranchReviewHold, match='OPEN_PR_SNAPSHOT_DUPLICATE_KEY'):
        strict_json(b'[{"head":"first","head":"second"}]')
