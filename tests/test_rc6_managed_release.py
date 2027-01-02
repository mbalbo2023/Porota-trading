"""Synthetic authenticated REST boundary tests; no actual GitHub/host requests."""
import pytest

from scripts import rc6_managed_release as managed


def test_managed_contract_exports_exact_primary_jobs_and_receipt():
    assert set(managed.CI_REQUIRED) == {
        'Infrastructure preflight', 'Isolated source product regression (no release artifact)',
        'Independent current and historical control regression',
        'V3 exact immutable V2 and current selector witness (source only)',
        'Repository tests / application when present'}
    assert set(managed.PREDEPLOY_REQUIRED) == {
        'Managed protected-main CI admission', 'Exact artifact predeploy gate',
        'RC6 required release evidence (offhost)'}

import base64, copy, hashlib, io, json, zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tests import test_porota_release as release_fixture
from scripts import rc6_ci_shard_quorum as shard_quorum

CI, PD, ART, PROMOTE = 701, 702, 703, 704
OWNER = {'login': managed.OWNER, 'id': managed.OWNER_ID}
REPO = {'full_name': managed.REPO, 'id': managed.REPO_ID}


def stamp(minutes):
    return (datetime(2026,12,28,12,tzinfo=timezone.utc) + timedelta(minutes=minutes)).isoformat().replace('+00:00','Z')


class REST:
    def __init__(self, rows, raw):
        self.rows, self.raw = rows, raw
        self.calls, self.downloads = [], []
        self.drift = None

    def get_json(self, path):
        assert path.startswith(managed.PREFIX)
        key = path.removeprefix(managed.PREFIX)
        self.calls.append(key)
        row = copy.deepcopy(self.rows.get(key, {}))
        if self.drift == key and self.calls.count(key) > 1:
            row['drift'] = True
        return row

    def download_zip_into(self, artifact_id, target, *, expected_size, max_bytes):
        self.downloads.append(artifact_id)
        assert artifact_id == ART and expected_size <= max_bytes
        target.write(self.raw)


def make_job(name, steps, run, source, start, end, job_id, conclusion='success'):
    return dict(name=name,id=job_id,run_id=run,run_attempt=1,head_sha=source,status='completed',
                conclusion=conclusion,started_at=stamp(start),completed_at=stamp(end),
                steps=[dict(name=s,number=i+1,status='completed',conclusion='success',
                            started_at=stamp(start+i+1),completed_at=stamp(start+i+2)) for i,s in enumerate(steps)])


def make_run(run, workflow, source, path, name, event, start, end):
    return dict(id=run,run_attempt=1,workflow_id=workflow,head_sha=source,head_branch='main',
                path=path+'@refs/heads/main',name=name,event=event,status='completed',
                conclusion='success',repository=REPO,head_repository=REPO,
                actor=OWNER,triggering_actor=OWNER,created_at=stamp(start-1),run_started_at=stamp(start),updated_at=stamp(end))


@pytest.fixture
def fixture():
    sample = release_fixture.ReleaseTests()
    sample.setUp()
    repo = sample.repo
    root = Path(__file__).resolve().parents[1]
    for path in (managed.CI_PATH, managed.PREDEPLOY_PATH, managed.PROMOTION_PATH,
                 "ops/policy/porota-policy.yaml", "ops/policy/sdk-archive-tests.json"):
        target=repo/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes((root/path).read_bytes())
    sample.git('add','.');sample.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','workflow source')
    source,tree=sample.git('rev-parse','HEAD'),sample.git('rev-parse','HEAD^{tree}')
    config=json.dumps({'config':{'User':'botuser','Env':['POROTA_BUILD_SHA='+source,'POROTA_CANDIDATE_TREE_SHA='+tree]}}).encode()
    digest=hashlib.sha256(config).hexdigest();sample.image_id='sha256:'+digest
    release_fixture._tar(sample.output/'porota-predeploy-image.tar.gz', {'manifest.json':json.dumps([{'Config':digest+'.json','RepoTags':['fixture:ci'],'Layers':[]}]).encode(),digest+'.json':config})
    release_fixture.build_bundle(repo,sample.output/'porota-deploy-bundle-v2.tgz',sample.output/'porota-deploy-bundle-v2-manifest.json')
    for name in ('code-tests.json','functional.json'):
        doc=json.loads((sample.output/name).read_bytes());doc.update(source_sha=source,source_tree=tree,image_id=sample.image_id);sample.write(name,doc)
    rows = {'/branches/main':dict(name='main',protected=True,commit={'sha':source}),
            '/git/commits/'+source:dict(sha=source,tree={'sha':tree})}
    for path, name, workflow in ((managed.CI_PATH,managed.CI_NAME,61),(managed.PREDEPLOY_PATH,managed.PREDEPLOY_NAME,62),(managed.PROMOTION_PATH,managed.PROMOTION_NAME,63)):
        raw=(repo/path).read_bytes()
        rows['/actions/workflows/'+path.rsplit('/',1)[-1]]=dict(id=workflow,name=name,path=path,state='active')
        rows['/contents/'+path+'?ref='+source]=dict(type='file',path=path,name=path.rsplit('/',1)[-1],encoding='base64',
            sha=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest(),size=len(raw),content=base64.b64encode(raw).decode())
    ci = make_run(CI,61,source,managed.CI_PATH,managed.CI_NAME,'push',0,40)
    pd = make_run(PD,62,source,managed.PREDEPLOY_PATH,managed.PREDEPLOY_NAME,'workflow_dispatch',41,80)
    promotion=make_run(PROMOTE,63,source,managed.PROMOTION_PATH,managed.PROMOTION_NAME,'workflow_dispatch',81,85)
    promotion.update(status='in_progress',conclusion=None)
    for run,row in ((CI,ci),(PD,pd),(PROMOTE,promotion)):
        rows[f'/actions/runs/{run}'] = row
        rows[f'/actions/runs/{run}/attempts/1'] = copy.deepcopy(row)
    ci_jobs=[]
    for i,(name,steps) in enumerate(managed.CI_REQUIRED.items()):
        start,end = [(1,6),(7,15),(7,22),(7,18),(23,26)][i]
        ci_jobs.append(make_job(name,steps,CI,source,start,end,800+i))
    for i,name in enumerate(sorted(managed.CI_OBSERVATIONS)):
        ci_jobs.append(make_job(name,(),CI,source,1,28,810+i,conclusion='skipped' if i else 'success'))
    for i,name in enumerate(sorted(managed.CI_PUSH_SKIPPED_OBSERVATIONS)):
        ci_jobs.append(make_job(name,(),CI,source,1,28,820+i,conclusion='skipped'))
    rows[f'/actions/runs/{CI}/attempts/1/jobs?per_page=100']=dict(total_count=len(ci_jobs),jobs=ci_jobs)
    pd_jobs=[]
    for i,(name,steps) in enumerate(managed.PREDEPLOY_REQUIRED.items()):
        start,end=[(42,45),(46,65),(66,69)][i]
        pd_jobs.append(make_job(name,steps,PD,source,start,end,900+i))
    rows[f'/actions/runs/{PD}/attempts/1/jobs?per_page=100']=dict(total_count=len(pd_jobs),jobs=pd_jobs)
    expected=dict(schema='rc6.managed-ci.v1',repository=managed.REPO,source_sha=source,source_tree=tree,
        ci_run_id=CI,ci_run_attempt=1,control_job_id=802,product_job_id=801,predeploy_run_id=PD,predeploy_run_attempt=1)
    # Source-bound governed proof fixture. The two policy files are exact
    # tracked bytes from the combined managed candidate, present in the real
    # Git tree and bundle. Counts/nodeids are deliberately synthetic and
    # digests are computed from those fixture collections, not runner claims.
    assert managed.release.managed_ci_policy((repo/'ops/policy/porota-policy.yaml').read_bytes()) is True
    sdk_hash=hashlib.sha256((repo/'ops/policy/sdk-archive-tests.json').read_bytes()).hexdigest()
    active_nodes=[f'tests/test_synthetic_active.py::test_case_{i}' for i in range(12)]
    archive_nodes=[f'tests/test_synthetic_archive.py::test_case_{i}' for i in range(4)]
    def collection_pin(nodes):
        return shard_quorum.manifest(source,tree,nodes)['collection_sha256']
    sdk_proof={"schema":"rc6.ci.sdk-partition.v1", "policy_sha256":sdk_hash,
               "active_collection_sha256":collection_pin(active_nodes),
               "archive_collection_sha256":collection_pin(archive_nodes),
               "focused_archive_sha256":collection_pin(archive_nodes[:3]),
               "active_collected_executed":12, "archive_collected_executed":4,
               "focused_archive_collected_executed":3,
               "discovery_scope_verified":"ARCHIVE_DISCOVERY_ONLY",
               "active_scope_verified":"SDK_ABSENT",
               "archive_scope_verified":"PINNED_OFFHOST_OVERLAY_ONLY"}
    def package(managed_ci=expected):
        code=json.loads((sample.output/'code-tests.json').read_bytes())
        code.update(managed_ci=managed_ci,runner_mode="GOVERNED_EXACT_SERIAL_SHARDS",
                    collection_sha256=collection_pin(active_nodes+archive_nodes),
                    shards=16,execution_workers=1,globally_discovered=16,retired_testcases=0,
                    retired=[],automatic_deploy=False,collected=16,executed=16,
                    sdk_partition=sdk_proof)
        sample.write('code-tests.json',code)
        (sample.output/'release.json').unlink(missing_ok=True)
        sample.api().create_release(sample.output,repo,image_id=sample.image_id,image_size_bytes=12345,run_id=PD,run_attempt=1)
        raw=io.BytesIO()
        with zipfile.ZipFile(raw,'w',compression=zipfile.ZIP_STORED) as zipped:
            for path in sorted(sample.output.iterdir()): zipped.writestr(path.name,path.read_bytes())
        payload=raw.getvalue()
        artifact=dict(id=ART,name='porota-predeploy-v2-'+source,expired=False,size_in_bytes=len(payload),
            digest='sha256:'+hashlib.sha256(payload).hexdigest(),created_at=stamp(50),updated_at=stamp(51),
            workflow_run=dict(id=PD,head_sha=source,head_branch='main',repository_id=managed.REPO_ID,head_repository_id=managed.REPO_ID))
        rows['/actions/artifacts/'+str(ART)]=artifact
        rows[f'/actions/runs/{PD}/artifacts?per_page=100']=dict(total_count=1,artifacts=[copy.deepcopy(artifact)])
        return REST(rows,payload)
    try:
        yield repo,expected,package
    finally:
        sample.doCleanups()


def common(fixture, *, in_progress=False):
    repo,expected,package=fixture;client=package()
    if in_progress:
        for path in (f'/actions/runs/{PD}', f'/actions/runs/{PD}/attempts/1'):
            client.rows[path].update(status='in_progress',conclusion=None)
    return dict(client=client,repository=repo,candidate_sha=expected['source_sha'],ci_run_id=CI,predeploy_run_id=PD)


def acquire_args(fixture,tmp_path):
    kwargs=common(fixture);client=kwargs['client']
    return {**kwargs,'directory':tmp_path/'promote'/'release','artifact_id':ART,
            'artifact_digest':client.rows['/actions/artifacts/'+str(ART)]['digest'],
            'promotion_run_id':PROMOTE,'promotion_run_attempt':1}


def provider_created_skew(rows, run_id):
    run = rows[f'/actions/runs/{run_id}']
    attempt = rows[f'/actions/runs/{run_id}/attempts/1']
    run['created_at'] = run['run_started_at']
    start = datetime.fromisoformat(run['run_started_at'].replace('Z', '+00:00'))
    attempt['created_at'] = (start + timedelta(seconds=1)).isoformat().replace('+00:00', 'Z')


def observed_dispatch_window(completed):
    # Exact created/start relationship reported by GitHub REST for run
    # 52571485919; other fields are synthetic, not live authority evidence.
    run_id = 52571485919
    source = 'a'*40
    args = dict(run_id=run_id, workflow_id=62, source=source,
                path=managed.PREDEPLOY_PATH, name=managed.PREDEPLOY_NAME,
                event='workflow_dispatch', completed=completed)
    run = make_run(run_id, 62, source, args['path'], args['name'], args['event'], 0, 1)
    start = '2026-12-29T17:09:23Z'
    updated = '2026-12-29T17:10:00Z' if completed else '2026-12-29T17:09:24Z'
    run.update(run_started_at=start, created_at=start, updated_at=updated,
               status='completed' if completed else 'in_progress',
               conclusion='success' if completed else None)
    prefix = f'/actions/runs/{run_id}'
    rows = {prefix: run, prefix+'/attempts/1': copy.deepcopy(run)}
    provider_created_skew(rows, run_id)
    return REST(rows, b''), args, prefix


@pytest.mark.parametrize('completed', [False, True])
def test_dispatch_attempt_one_accepts_exact_observed_provider_second_skew(completed):
    client, args, prefix = observed_dispatch_window(completed)
    capture = managed._Capture(client)
    assert managed._run(capture, **args) == (
        managed._timestamp(client.rows[prefix]['run_started_at']),
        managed._timestamp(client.rows[prefix+'/attempts/1']['updated_at']))
    capture.reobserve()


@pytest.mark.parametrize('completed', [False, True])
@pytest.mark.parametrize('defect,reason', [
    ('over_one_second', 'RUN_WINDOW'), ('reverse_skew', 'RUN_WINDOW'),
    ('queue_skew', 'RUN_WINDOW'), ('run_created_after_start', 'RUN_WINDOW'),
    ('start_drift', 'RUN_WINDOW'), ('run_updated_before_start', 'RUN_WINDOW'),
    ('attempt_updated_before_creation', 'RUN_WINDOW'), ('push_skew', 'RUN_WINDOW'),
    ('retry', 'RUN_IDENTITY'), ('replay', 'RUN_IDENTITY'),
    ('wrong_actor', 'DISPATCH_ACTOR'), ('wrong_triggering_actor', 'DISPATCH_ACTOR'),
])
def test_dispatch_second_skew_does_not_relax_other_run_windows(completed, defect, reason):
    client, args, prefix = observed_dispatch_window(completed)
    run, attempt = client.rows[prefix], client.rows[prefix+'/attempts/1']
    if defect == 'over_one_second': attempt['created_at'] = '2026-12-29T17:09:25Z'
    elif defect == 'reverse_skew': attempt['created_at'] = '2026-12-29T17:09:22Z'
    elif defect == 'queue_skew':
        run['created_at'] = '2026-12-29T17:09:20Z'
        attempt['created_at'] = '2026-12-29T17:09:21Z'
    elif defect == 'run_created_after_start': run['created_at'] = attempt['created_at']
    elif defect == 'start_drift': attempt['run_started_at'] = '2026-12-29T17:09:24Z'
    elif defect == 'run_updated_before_start': run['updated_at'] = '2026-12-29T17:09:22Z'
    elif defect == 'attempt_updated_before_creation': attempt['updated_at'] = attempt['run_started_at']
    elif defect == 'push_skew':
        run['event'] = attempt['event'] = args['event'] = 'push'
    elif defect == 'retry': attempt['run_attempt'] = 2
    elif defect == 'replay': attempt['id'] -= 1
    elif defect == 'wrong_actor': attempt['actor'] = {'login':'other','id':2}
    else: attempt['triggering_actor'] = {'login':'other','id':2}
    with pytest.raises(managed.ManagedHold, match='MANAGED_RELEASE_'+reason):
        managed._run(managed._Capture(client), **args)


@pytest.mark.parametrize('completed', [False, True])
def test_dispatch_created_second_remains_pinned_per_endpoint_on_reobservation(completed):
    client, args, prefix = observed_dispatch_window(completed)
    capture = managed._Capture(client)
    managed._run(capture, **args)
    # The new pair would independently satisfy the strict equality path, but
    # a changed immutable field on either endpoint cannot replace pinned data.
    client.rows[prefix+'/attempts/1']['created_at'] = client.rows[prefix]['created_at']
    with pytest.raises(managed.ManagedHold, match='MANAGED_RELEASE_REST_DRIFT'):
        capture.reobserve()


@pytest.mark.parametrize('skew', [False, True])
def test_control_exact_receipt_and_no_download(fixture, skew):

    kwargs=common(fixture,in_progress=True)
    if skew:
        provider_created_skew(kwargs['client'].rows, PD)
    assert managed.control(**kwargs)==fixture[1]
    assert not kwargs['client'].downloads
    assert kwargs['client'].calls.count('/branches/main') == 2


@pytest.mark.parametrize('defect',['unprotected','moved','tree','foreign_repo','push_event','retry','workflow_id',
        'workflow_bytes','dispatch_actor','ci_summary','job_duplicate','step_skipped','step_missing','observer_failed','drift'])
def test_control_fails_closed(fixture,defect):
    kwargs=common(fixture,in_progress=True);client=kwargs['client'];rows=client.rows
    ci=rows[f'/actions/runs/{CI}'];pd=rows[f'/actions/runs/{PD}']
    jobs=rows[f'/actions/runs/{CI}/attempts/1/jobs?per_page=100']['jobs']
    if defect=='unprotected': rows['/branches/main']['protected']=False
    elif defect=='moved': rows['/branches/main']['commit']['sha']='a'*40
    elif defect=='tree': rows['/git/commits/'+kwargs['candidate_sha']]['tree']['sha']='a'*40
    elif defect=='foreign_repo': ci['head_repository']={'full_name':managed.REPO,'id':1}
    elif defect=='push_event': ci['event']='pull_request'
    elif defect=='retry': ci['run_attempt']=2
    elif defect=='workflow_id': ci['workflow_id']=99
    elif defect=='workflow_bytes': rows['/contents/'+managed.CI_PATH+'?ref='+kwargs['candidate_sha']]['content']='AAAA'
    elif defect=='dispatch_actor': pd['actor']={'login':'other','id':2}
    elif defect=='ci_summary': jobs[4]['started_at']=stamp(3)
    elif defect=='job_duplicate': jobs[1]['id']=jobs[0]['id']
    elif defect=='step_skipped': jobs[2]['steps'][-1]['conclusion']='skipped'
    elif defect=='step_missing': jobs[1]['steps'].pop()
    elif defect=='observer_failed': next(j for j in jobs if j['name'] in managed.CI_OBSERVATIONS)['conclusion']='failure'
    elif defect=='drift': client.drift='/branches/main'
    with pytest.raises(managed.ManagedHold): managed.control(**kwargs)
    assert not client.downloads


@pytest.mark.parametrize('skew', [False, True])
def test_acquire_actual_zip_release_tree_and_control_receipt(fixture,tmp_path,skew):
    kwargs=acquire_args(fixture,tmp_path)
    if skew:
        provider_created_skew(kwargs['client'].rows, PD)
        provider_created_skew(kwargs['client'].rows, PROMOTE)
    receipt=managed.acquire(**kwargs)
    assert receipt['managed_ci']==fixture[1] and receipt['artifact_id']==ART
    assert receipt['promotion_run_id']==PROMOTE and receipt['promotion_run_attempt']==1
    assert receipt['artifact_digest']==kwargs['artifact_digest']
    assert receipt['release_sha256']==hashlib.sha256((kwargs['directory']/'release.json').read_bytes()).hexdigest()
    assert kwargs['client'].downloads==[ART]
    assert json.loads((kwargs['directory'].parent/'download.json').read_bytes())==receipt
    assert (kwargs['directory'].parent/'source'/'app.py').read_text()=='answer = 42\n'


@pytest.mark.parametrize('defect',['artifact_digest','artifact_id','artifact_expired','artifact_window','artifact_list',
    'artifact_repo','skipped_admit','failed_upload','duplicate_predeploy','bytes','receipt_drift','remote_drift','destination','promotion_retry','promotion_foreign','promotion_before_predeploy'])
def test_acquisition_rejects_negative_evidence(fixture,tmp_path,defect):
    kwargs=acquire_args(fixture,tmp_path);client=kwargs['client'];rows=client.rows
    artifact=rows['/actions/artifacts/'+str(ART)];listing=rows[f'/actions/runs/{PD}/artifacts?per_page=100']
    jobs=rows[f'/actions/runs/{PD}/attempts/1/jobs?per_page=100']['jobs']
    if defect=='artifact_digest': kwargs['artifact_digest']='sha256:'+'a'*64
    elif defect=='artifact_id': kwargs['artifact_id']=ART+1
    elif defect=='artifact_expired': artifact['expired']=True;listing['artifacts'][0]['expired']=True
    elif defect=='artifact_window': artifact['created_at']=stamp(44);listing['artifacts'][0]['created_at']=stamp(44)
    elif defect=='artifact_list': listing['total_count']=3
    elif defect=='artifact_repo': artifact['workflow_run']['repository_id']=1;listing['artifacts'][0]['workflow_run']['repository_id']=1
    elif defect=='skipped_admit': jobs[0]['conclusion']='skipped'
    elif defect=='failed_upload': jobs[1]['steps'][3]['conclusion']='failure'
    elif defect=='duplicate_predeploy': jobs[1]['id']=jobs[0]['id']
    elif defect=='bytes': client.raw=client.raw[:-1]+b'X'
    elif defect=='receipt_drift':
        altered={**fixture[1],'ci_run_id':CI+100}
        client=fixture[2](altered);kwargs['client']=client
        kwargs['artifact_digest']=client.rows['/actions/artifacts/'+str(ART)]['digest']
    elif defect=='remote_drift': client.drift='/actions/artifacts/'+str(ART)
    elif defect=='destination': kwargs['directory'].mkdir(parents=True)
    elif defect=='promotion_retry': kwargs['promotion_run_attempt']=2
    elif defect=='promotion_foreign': rows[f'/actions/runs/{PROMOTE}']['head_branch']='topic'
    elif defect=='promotion_before_predeploy':
        for path in (f'/actions/runs/{PROMOTE}',f'/actions/runs/{PROMOTE}/attempts/1'):
            rows[path].update(created_at=stamp(69),run_started_at=stamp(70))
    with pytest.raises(managed.ManagedHold): managed.acquire(**kwargs)
    assert not (kwargs['directory'].parent/'download.json').exists()


def test_cli_context_requires_exact_main_actor_job_and_attempt():
    env={'GITHUB_REPOSITORY':managed.REPO,'GITHUB_REPOSITORY_ID':str(managed.REPO_ID),'GITHUB_REF':'refs/heads/main',
         'GITHUB_REF_PROTECTED':'true','GITHUB_SHA':'a'*40,'GITHUB_EVENT_NAME':'workflow_dispatch','GITHUB_RUN_ATTEMPT':'1',
         'GITHUB_ACTOR':managed.OWNER,'GITHUB_TRIGGERING_ACTOR':managed.OWNER,'GITHUB_ACTOR_ID':str(managed.OWNER_ID),
         'GITHUB_JOB':'admit','GITHUB_RUN_ID':str(PD),'GITHUB_WORKFLOW_REF':managed.REPO+'/'+managed.PREDEPLOY_PATH+'@refs/heads/main',
         'GITHUB_WORKFLOW_SHA':'a'*40}
    managed._context(env,candidate='a'*40,operation='control',predeploy_run_id=PD)
    for key in env:
        with pytest.raises(managed.ManagedHold):
            managed._context({**env,key:'wrong'},candidate='a'*40,operation='control',predeploy_run_id=PD)
    for job in ('admit','promote'):
        managed._context({**env,'GITHUB_JOB':job,'GITHUB_WORKFLOW_REF':managed.REPO+'/'+managed.PROMOTION_PATH+'@refs/heads/main'},
                         candidate='a'*40,operation='acquire')
    with pytest.raises(managed.ManagedHold): managed._context(env,candidate='a'*40,operation='acquire')


def test_managed_ci_job_policy_covers_exact_reviewed_workflow():
    import yaml
    doc = yaml.safe_load((Path(__file__).resolve().parents[1]/managed.CI_PATH).read_bytes())
    names = {j['name']: j for j in doc['jobs'].values()}
    assert set(names) == set(managed.CI_REQUIRED) | managed.CI_OBSERVATIONS | managed.CI_PUSH_SKIPPED_OBSERVATIONS
    assert set(managed.CI_PUSH_SKIPPED_OBSERVATIONS) == {
        'Observe V3 legacy product routes only (HOLD)',
        'Observe V3 legacy control routes only (HOLD)',
        'Authenticate prior exact V3 route diagnostics (HOLD)',
        'Observe supplemental provisioner history only (HOLD)'}
    for name in managed.CI_PUSH_SKIPPED_OBSERVATIONS:
        predicate = names[name]['if']
        assert "github.event_name == 'pull_request'" in predicate
        assert 'github.event.pull_request.draft == true' in predicate
    supplement = names['Observe supplemental provisioner history only (HOLD)']
    assert supplement['permissions'] == {'contents': 'read'}
    assert 'environment' not in supplement and 'outputs' not in supplement
    for name, steps in managed.CI_REQUIRED.items():
        declared = [step.get('name') for step in names[name]['steps']]
        assert tuple(step for step in declared if step in steps) == steps
    assert tuple(step['name'] for step in names[managed.SELECTOR]['steps']) == managed.CI_REQUIRED[managed.SELECTOR]
    summary = doc['jobs']['application']
    assert {doc['jobs'][job]['name'] for job in summary['needs']} == set(managed.CI_REQUIRED) - {summary['name']}


@pytest.mark.parametrize('defect,reason', [
    ('missing_selector', 'JOB_SET'), ('selector_skipped', 'JOB_RESULT'),
    ('selector_failed', 'JOB_RESULT'), ('selector_bad_step', 'STEP_RESULT'),
    ('selector_missing_step', 'STEP_SET'), ('selector_wrong_sha', 'JOB_IDENTITY'),
    ('selector_late', 'CI_SUMMARY_ORDER'), ('product_acquisition_skipped', 'STEP_RESULT'),
    ('control_acquisition_skipped', 'STEP_RESULT'), ('missing_draft_job', 'JOB_SET'),
    ('draft_job_succeeded', 'OBSERVATION_JOB_RESULT'), ('draft_job_failed', 'OBSERVATION_JOB_RESULT'),
    ('supplement_missing', 'JOB_SET'), ('supplement_succeeded', 'OBSERVATION_JOB_RESULT'),
    ('supplement_failed', 'OBSERVATION_JOB_RESULT'), ('unknown_job', 'JOB_IDENTITY'), ('duplicate_draft_job', 'JOB_IDENTITY'),
])
def test_control_denies_inexact_current_ci_roster_and_selector(fixture, defect, reason):
    kwargs = common(fixture, in_progress=True)
    client = kwargs['client']
    rows = client.rows[f'/actions/runs/{CI}/attempts/1/jobs?per_page=100']
    jobs = rows['jobs']
    selector = next(j for j in jobs if j['name'] == managed.SELECTOR)
    draft = next(j for j in jobs if j['name'] in managed.CI_PUSH_SKIPPED_OBSERVATIONS)
    if defect == 'missing_selector': jobs.remove(selector); rows['total_count'] -= 1
    elif defect == 'selector_skipped': selector['conclusion'] = 'skipped'
    elif defect == 'selector_failed': selector['conclusion'] = 'failure'
    elif defect == 'selector_bad_step': selector['steps'][-1]['conclusion'] = 'skipped'
    elif defect == 'selector_missing_step': selector['steps'].pop()
    elif defect == 'selector_wrong_sha': selector['head_sha'] = 'b'*40
    elif defect == 'selector_late': selector['completed_at'] = stamp(25)
    elif defect in ('product_acquisition_skipped', 'control_acquisition_skipped'):
        role = 'product' if defect.startswith('product') else 'control'
        job = next(j for j in jobs if j['name'] == (managed.PRODUCT if role == 'product' else managed.CONTROL))
        step = next(s for s in job['steps'] if s['name'] == f'Acquire exact authenticated historical {role} source evidence')
        step['conclusion'] = 'skipped'
    elif defect == 'missing_draft_job': jobs.remove(draft); rows['total_count'] -= 1
    elif defect == 'draft_job_succeeded': draft['conclusion'] = 'success'
    elif defect == 'draft_job_failed': draft['conclusion'] = 'failure'
    elif defect.startswith('supplement_'):
        supplement = next(j for j in jobs if j['name'] == 'Observe supplemental provisioner history only (HOLD)')
        if defect == 'supplement_missing':
            jobs.remove(supplement); rows['total_count'] -= 1
        else:
            supplement['conclusion'] = 'success' if defect == 'supplement_succeeded' else 'failure'
    elif defect == 'unknown_job': draft['name'] = 'Unreviewed observation'
    elif defect == 'duplicate_draft_job': draft['name'] = next(
        j['name'] for j in jobs if j is not draft and j['name'] in managed.CI_PUSH_SKIPPED_OBSERVATIONS)
    with pytest.raises(managed.ManagedHold, match='MANAGED_RELEASE_'+reason):
        managed.control(**kwargs)
    assert not client.downloads
