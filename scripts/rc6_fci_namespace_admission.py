"""Admit ONLY the exact blocked #323 FCI physical receipt for diagnostics.

No success binder, no claim/renewal, no release/rearm authority.
"""
import hashlib
import io
import json
import stat
import zipfile
from datetime import datetime
from zoneinfo import ZoneInfo

from scripts import porota_actions_host as host
from scripts import rc6_managed_release as managed
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

SOURCE='c2c334897bb9579256586529d4fa72b6b91bc2ee'
TREE='1e2a554a777d4a5bc98ba4febdf0256ae4122754'
RUN=52764168258
ARTIFACT=18245759840
ZIP_DIGEST='sha256:6f14a8ca4016adc93f84c3c94102ac7380bd3d35a8fb66c6a8cbfe33df598ad7'
RUNTIME_DIGEST='2ba58df16bd838a78425044a9231b09aa2e1737f45d035b906904a3781a03198'
PROMOTE_WORKFLOW_DIGEST='54035e52457ef813955d539a17cfc5e65ba192074ae312eec6a08b9e8672b5a9'
ROLE='EXACT_FCI_NAMESPACE_FAILURE_METADATA_ONLY'
FAILURE={'exit_code':1,'reason':'FCI_RELEASE_SOURCE_REFRESH_FAILED','role':'release_evidence','source':'RC6_RELEASE_EVIDENCE','state':'NO_VERIFICADO'}
MAX_ZIP=2*1024**2
MEMBERS={'download.json':4096,'runtime.json':131072,'dashboard-playwright.json':host.DASHBOARD_RECEIPT_MAX_BYTES,
         'reports/rc6_paper_retrospective_latest.json':16*1024**2,
         'reports/scalping_retrospective_latest.json':16*1024**2}


class Hold(ValueError):
    pass


def need(ok,reason):
    if not ok:raise Hold('FCI_DIAGNOSTIC_'+reason)


def sha(raw):return hashlib.sha256(raw).hexdigest()


def _pause(runtime,expected_digest):
    p=runtime.get('operator_pause')
    need(type(p) is dict and set(p)=={'intent','predecessor_gate','successor_gate'}
         and p['predecessor_gate'] in ('OBSERVER_STOPPED','OPERATOR_NO_GO_PENDING_EXPLICIT_REARM')
         and p['successor_gate']=='OPERATOR_NO_GO_PENDING_EXPLICIT_REARM','PAUSE')
    intent=p['intent']
    need(type(intent) is dict and set(intent)=={'status','receipt_sha256','operator_comment_id','rearm_run_id','issued_at_ar','candidate_sha','candidate_tree_sha'}
         and intent['status']=='PAPER_PAUSED_BY_OPERATOR' and type(expected_digest) is str
         and managed._digest('sha256:'+expected_digest) and intent['receipt_sha256']==expected_digest
         and managed._sha(intent['candidate_sha']) and managed._sha(intent['candidate_tree_sha'])
         and managed._id(intent['operator_comment_id']) and managed._id(intent['rearm_run_id']),'PAUSE')
    at=datetime.fromisoformat(intent['issued_at_ar'])
    need(at.utcoffset() is not None and at.utcoffset()==at.astimezone(ZoneInfo('America/Argentina/Buenos_Aires')).utcoffset(),'PAUSE_TIME')
    return p


def verified_failure(runtime_raw,download_raw,*,expected_pause_sha256):
    need(type(runtime_raw) is bytes and sha(runtime_raw)==RUNTIME_DIGEST,'RUNTIME_DIGEST')
    r=host.decode_receipt(runtime_raw);d=host.decode_receipt(download_raw)
    from scripts.porota_rootless_host import download_evidence, validate_resource_evidence, paper_only_runtime
    need(r.get('schema')=='porota.rootless.deploy.v1' and r.get('state')=='BLOQUEADO'
         and r.get('transport_failure')=='RELEASE_EVIDENCE_REFRESH_INCOMPLETE' and r.get('release_evidence')==FAILURE
         and r.get('phase')=='COMPLETE' and r.get('source_sha')==SOURCE and r.get('source_tree')==TREE
         and r.get('attempt')==str(RUN)+'-1' and r.get('deployment_sha')==SOURCE
         and r.get('operating_mode')=='PRODUCTION_PAPER' and r.get('execution_mode')=='SIMULATION'
         and type(r.get('real_orders_sent')) is int and r['real_orders_sent']==0
         and r.get('ppi_watch_touched') is False and r.get('boca_touched') is False
         and r.get('market_provider')=='IOL_REST' and paper_only_runtime(r),'FAILURE_SCOPE')
    phases=r['deployment_phases']
    need(phases['physical_installation']['state']=='DESPLEGADO' and phases['initial_health']['state']=='VALIDADO_RUNTIME'
         and phases['integral_audit']['state']=='BLOQUEADO' and phases['integral_audit']['reason']=='HOST_PROCEDURE_INCOMPLETE',
         'PHYSICAL_ONLY')
    need(r['health']['dashboard']=='healthy' and r['health']['observer']=='running' and r['health']['orders_guard']=='BLOCKED'
         and r['cleanup']['state']=='COMPLETE' and r['transfer_cleanup']=='COMPLETE','PAPER_HEALTH')
    validate_resource_evidence(r['health']['resources'],paper_only=True)
    need(d.get('source_sha')==SOURCE and d.get('source_tree')==TREE and d.get('deployment_sha')==SOURCE
         and d.get('promotion_run_id')==RUN and type(d.get('promotion_run_attempt')) is int and d['promotion_run_attempt']==1
         and managed._id(d.get('run_id')) and type(d.get('run_attempt')) is int and d['run_attempt']==1
         and managed._id(d.get('artifact_id')) and managed._digest(d.get('artifact_digest'))
         and d.get('image_id')==r.get('image_id') and managed._digest(r.get('image_id')),'DOWNLOAD')
    release={'source_sha':SOURCE,'source_tree':TREE,'image_id':r['image_id'],'build_run_id':d['run_id'],'build_run_attempt':1}
    expected=download_evidence(download_raw,release)
    need(all(r.get(k)==v for k,v in expected.items()),'DOWNLOAD')
    roles=r['roles'];db=r['database']
    need(type(roles) is dict and set(roles)=={'observer','dashboard'} and roles['observer']!=roles['dashboard']
         and all(type(cid) is str and managed._digest('sha256:'+cid) for cid in roles.values())
         and type(db) is dict and set(db)=={'device','inode','dataset_sha256','paper_mode','real_orders_sent'}
         and type(db['device']) is int and db['device']>=0 and type(db['inode']) is int and db['inode']>0
         and managed._digest('sha256:'+db['dataset_sha256']) and db['paper_mode']=='PRODUCTION_PAPER'
         and type(db['real_orders_sent']) is int and db['real_orders_sent']==0
         and managed._digest('sha256:'+r['release_manifest_sha256']),'PHYSICAL_IDENTITY')
    proof=_pause(r,expected_pause_sha256)
    return {'schema':'rc6.fci-failed-physical-diagnostic-admission.v1','role':ROLE,'state':'BLOCKED_RELEASE_PHYSICAL_ONLY',
            'source_sha':SOURCE,'source_tree':TREE,'image_id':r['image_id'],'attempt':r['attempt'],'roles':roles,
            'database':db,'operator_pause':proof,'release_manifest_sha256':r['release_manifest_sha256'],
            'runtime_receipt_sha256':RUNTIME_DIGEST,'original_promotion_run_id':RUN,
            'physical_installation':'DESPLEGADO','initial_health':'VALIDADO_RUNTIME','host_procedure':'BLOQUEADO',
            'integral_audit':'BLOQUEADO','current_runtime_state':'NO_VERIFICADO','release_authority':False,
            'admission_authority':False,'mutation_authority':False,'automatic_go':False}


def archive(raw):
    need(type(raw) is bytes and len(raw)<=MAX_ZIP and 'sha256:'+sha(raw)==ZIP_DIGEST,'ZIP_DIGEST')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        rows=z.infolist(); names={i.filename for i in rows}
        need({'runtime.json','download.json'}<=names<=set(MEMBERS) and len(names)==len(rows),'ZIP_MEMBERS')
        for i in rows:
            need(not i.is_dir() and not i.flag_bits&1 and stat.S_IFMT(i.external_attr>>16) in (0,stat.S_IFREG)
                 and i.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
                 and 0<i.file_size<=MEMBERS[i.filename] and 0<i.compress_size<=len(raw)
                 and i.file_size<=rest.MAX_ZIP_EXPANSION_RATIO*i.compress_size,'ZIP_MEMBER')
        spans=rest._strict_zip32_envelope(raw,z,rows)
        for i in rows:
            if i.compress_type==zipfile.ZIP_DEFLATED:rest._deflate_consumes_exact_zip_bytes(raw,*spans[i.filename],i.file_size)
        return z.read('runtime.json'),z.read('download.json')


def _steps(job,names,window):
    steps=job['steps'];need(type(steps) is list and 0<len(steps)<=150
         and all(type(x) is dict and managed._id(x.get('number')) for x in steps)
         and len({x['number'] for x in steps})==len(steps),'STEPS')
    previous,number=window[0],0; result={}
    for name,conclusion in names:
        matching=[x for x in steps if x.get('name')==name];need(len(matching)==1,'STEPS')
        step=matching[0]; began=managed._timestamp(step['started_at']); ended=managed._timestamp(step['completed_at'])
        need(step.get('status')=='completed' and step.get('conclusion')==conclusion and step['number']>number
             and previous<=began<=ended<=window[1],'FAILED_STEP_WINDOW')
        result[name]=(began,ended); previous,number=ended,step['number']
    return result


def authenticate(*,client,repository,expected_pause_sha256):
    """Authenticates only this historical non-success producer and two members."""
    try:
        repo,tree=managed._checkout(repository,SOURCE);need(tree==TREE,'SOURCE_TREE')
        capture=managed._Capture(client)
        branch=capture.get('/branches/main');current=branch['commit']['sha']
        need(branch.get('name')=='main' and branch.get('protected') is True and managed._sha(current),'MAIN')
        managed._git(repo,'merge-base','--is-ancestor',SOURCE,current)
        commit=capture.get('/git/commits/'+SOURCE);need(commit['sha']==SOURCE and commit['tree']['sha']==TREE,'SOURCE_TREE')
        need(sha(managed._git(repo,'show',SOURCE+':'+managed.PROMOTION_PATH))==PROMOTE_WORKFLOW_DIGEST,'PRODUCER_BYTES')
        workflow=managed._workflow(capture,repo,SOURCE,managed.PROMOTION_PATH,managed.PROMOTION_NAME)
        prefix=f'/actions/runs/{RUN}'
        run,attempt=capture.get(prefix),capture.get(prefix+'/attempts/1')
        for row in (run,attempt):
            need(type(row.get('id')) is int and row['id']==RUN and type(row.get('run_attempt')) is int and row['run_attempt']==1
                 and row.get('workflow_id')==workflow and row.get('head_sha')==SOURCE and row.get('head_branch')=='main'
                 and row.get('name')==managed.PROMOTION_NAME and row.get('event')=='workflow_dispatch'
                 and rest._workflow_path_exact(row.get('path'),managed.PROMOTION_PATH,branch='main',sha=SOURCE)
                 and managed._repo(row.get('repository')) and managed._repo(row.get('head_repository'))
                 and managed._owner(row.get('actor')) and managed._owner(row.get('triggering_actor'))
                 and row.get('status')=='completed' and row.get('conclusion')=='failure','FAILED_RUN')
        start,end=managed._timestamp(attempt['run_started_at']),managed._timestamp(attempt['updated_at'])
        need(managed._timestamp(run['run_started_at'])==start and managed._timestamp(run['updated_at'])>=end
             and managed._timestamp(run['created_at'])==managed._timestamp(attempt['created_at'])<=start<=end,'FAILED_RUN_WINDOW')
        j=capture.get(prefix+'/attempts/1/jobs?per_page=100')
        rows=j['jobs'];names=('Managed exact artifact admission','Promote the tested artifact and verify runtime')
        need(type(j.get('total_count')) is int and j['total_count']==2 and type(rows) is list and len(rows)==2
             and {v.get('name') for v in rows}==set(names) and len({v.get('id') for v in rows})==2,'JOBS')
        jobs={v['name']:v for v in rows}; windows={}
        for name,conclusion in zip(names,('success','failure')):
            v=jobs[name];began,ended=managed._timestamp(v['started_at']),managed._timestamp(v['completed_at'])
            need(managed._id(v.get('id')) and type(v.get('run_id')) is int and v['run_id']==RUN
                 and type(v.get('run_attempt')) is int and v['run_attempt']==1 and v.get('head_sha')==SOURCE
                 and v.get('status')=='completed' and v.get('conclusion')==conclusion and start<=began<=ended<=end,'JOB_IDENTITY')
            windows[name]=(began,ended)
        need(windows[names[0]][1]<=windows[names[1]][0],'JOB_ORDER')
        managed._steps(jobs[names[0]],('Checkout exact reviewed main','Verify exact immutable Predeploy artifact'),*windows[names[0]])
        upload='Preserve physical evidence, including failures'
        steps=_steps(jobs[names[1]],(('Checkout exact product revision','success'),('Verify and download the exact tested release','success'),
                                     ('Execute rootless procedure and verify physical receipt','failure'),(upload,'success')),windows[names[1]])
        listing=capture.get(prefix+'/artifacts?per_page=100');detail=capture.get(f'/actions/artifacts/{ARTIFACT}')
        checked,digest,size=rest._artifact_identity(listing,detail,name=f'porota-runtime-{RUN}-1',sha=SOURCE,run_id=RUN,attempt_window=(start,end))
        link=detail['workflow_run']
        need(checked==ARTIFACT and 'sha256:'+digest==ZIP_DIGEST and 0<size<=MAX_ZIP and
             steps[upload][0]<=managed._timestamp(detail['created_at'])<=managed._timestamp(detail['updated_at'])<=steps[upload][1]
             and type(link.get('repository_id')) is int and link['repository_id']==managed.REPO_ID
             and type(link.get('head_repository_id')) is int and link['head_repository_id']==managed.REPO_ID
             and link.get('head_branch')=='main','ARTIFACT')
        raw=client.get_zip(ARTIFACT);need(len(raw)==size,'ZIP_SIZE')
        runtime,download=archive(raw);expected=verified_failure(runtime,download,expected_pause_sha256=expected_pause_sha256)
        capture.reobserve();need(managed._checkout(repo,SOURCE)[1]==TREE,'CHECKOUT_DRIFT')
        return expected
    except Hold:raise
    except (ValueError,KeyError,TypeError,OSError,RuntimeError,AttributeError,OverflowError,zipfile.BadZipFile):
        raise Hold('FCI_DIAGNOSTIC_EVIDENCE_UNVERIFIED') from None
