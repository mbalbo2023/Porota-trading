"""Diagnostic duplicate gate must remain incapable of admitting a release."""
import copy
import pytest
from scripts import rc6_managed_release as managed
from scripts import rc6_ci_tree_equivalence as equiv
from tests.test_rc6_managed_release import make_job, make_run, stamp, REPO


@pytest.fixture
def snapshot():
    base, head, main, tree, blob = (n * 40 for n in 'abcde')
    run = copy.deepcopy(make_run(701, 61, head, managed.CI_PATH, managed.CI_NAME, 'pull_request', 2, 40))
    run.update(path=managed.CI_PATH, head_branch='feature/x', pull_requests=[])
    jobs = []
    for i, (name, steps) in enumerate(managed.CI_REQUIRED.items()):
        start, end = [(3,8),(9,17),(9,24),(9,18),(25,28)][i]
        jobs.append(make_job(name, steps, 701, head, start, end, 800+i))
    for i, name in enumerate(sorted(managed.CI_OBSERVATIONS | managed.CI_PUSH_SKIPPED_OBSERVATIONS)):
        jobs.append(make_job(name, (), 701, head, 3, 4, 810+i, 'skipped'))
    return dict(branch={'name':'main','protected':True,'commit':{'sha':main}},
        main_commit={'sha':main,'tree':{'sha':tree},'parents':[{'sha':base}]},
        head_commit={'sha':head,'tree':{'sha':tree}}, associated_pr_numbers=[19],
        pr={'number':19,'created_at':stamp(0),'merged_at':stamp(42),'merged':True,'state':'closed',
            'draft':False,'merge_commit_sha':main,'head':{'sha':head,'ref':'feature/x','repo':copy.deepcopy(REPO)},
            'base':{'sha':base,'ref':'main','repo':copy.deepcopy(REPO)}},
        workflow={'id':61,'name':managed.CI_NAME,'path':managed.CI_PATH,'state':'active'},
        workflow_blobs={'base':blob,'head':blob,'main':blob},run=run,attempt=copy.deepcopy(run),
        jobs={'total_count':len(jobs),'jobs':jobs},
        source_receipt={'schema':'rc6.source-product-regression.v1','status':'SOURCE_ONLY_GREEN',
            'source_sha':head,'source_tree_sha':tree,'artifact_admission':False,'automatic_go':False,
            'image':'NOT_BUILT','artifact':'NOT_CREATED','runtime':'NO_VERIFICADO','errors':0,'failures':0,
            'skipped':0,'discovered':20,'executed':20,'active':16,'archive':4,'retired_testcases':2,
            'globally_discovered':22,'collection_sha256':'f'*64,'junit_sha256':'a'*64})


def test_exact_duplicate_is_advisory_only(snapshot):
    r = equiv.analyze(snapshot)
    assert r['status']=='EXACT_DUPLICATE_SOURCE_TREE_OBSERVED'
    assert r['source_tests']==20 and r['main_ci_required'] is True
    assert all(r[key] is False for key in ('skip_tests','automatic_go','artifact_admission','runtime_authority','authenticated_acquisition'))


@pytest.mark.parametrize('path,value', [
    (('head_commit','tree','sha'),'f'*40), (('branch','protected'),False),
    (('branch','commit','sha'),'f'*40), (('pr','merged'),False), (('pr','draft'),True),
    (('pr','head','repo','id'),42), (('pr','base','ref'),'dev'), (('pr','merge_commit_sha'),'f'*40),
    (('associated_pr_numbers',),[20]), (('main_commit','parents',0,'sha'),'f'*40),
    (('workflow_blobs','base'),'f'*40), (('workflow','state'),'disabled_manually'),
    (('run','event'),'push'), (('attempt','run_attempt'),2), (('run','head_sha'),'f'*40),
    (('run','pull_requests'),[{'number':20}]), (('run','updated_at'),stamp(44)),
    (('jobs','jobs',0,'conclusion'),'failure'), (('jobs','jobs',0,'steps',0,'conclusion'),'skipped'),
    (('jobs','total_count'),5), (('associated_pr_numbers',),[True]), (('attempt','id'),True),
    (('attempt','workflow_id'),True), (('source_receipt','globally_discovered'),22.0), (('source_receipt','executed'),19), (('source_receipt','skipped'),1),
    (('source_receipt','source_tree_sha'),'f'*40), (('source_receipt','artifact_admission'),True),
    (('source_receipt','junit_sha256'),'not-a-digest'), (('source_receipt','active'),15),
])
def test_missing_or_changed_evidence_denies_diagnostic(snapshot,path,value):
    node=snapshot
    for key in path[:-1]: node=node[key]
    node[path[-1]]=value
    with pytest.raises(equiv.TreeEquivalenceHold): equiv.analyze(snapshot)


@pytest.mark.parametrize('outcome', ['missing', 'failure', 'success', 'skipped'])
def test_pr_only_observation_roster_remains_exact_and_non_authorizing(snapshot, outcome):
    name = 'Authenticate prior exact V3 route diagnostics (HOLD)'
    assert name in managed.CI_PUSH_SKIPPED_OBSERVATIONS
    rows = snapshot['jobs']['jobs']
    row = next(item for item in rows if item['name'] == name)
    if outcome == 'missing':
        rows.remove(row)
        snapshot['jobs']['total_count'] -= 1
    else:
        row['conclusion'] = outcome
    if outcome in ('missing', 'failure'):
        with pytest.raises(equiv.TreeEquivalenceHold):
            equiv.analyze(snapshot)
    else:
        result = equiv.analyze(snapshot)
        assert result['main_ci_required'] is True
        assert all(result[key] is False for key in (
            'skip_tests', 'automatic_go', 'artifact_admission', 'runtime_authority',
            'authenticated_acquisition'))
