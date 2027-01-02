"""SOURCE_ONLY additive route diagnostics; no test delegation or release.

Proposed next-CI diagnostic worker. Exact parent product discovery/SDK and
control selection helpers reused without modifying their scopes or receipts.
All raw pytest nodeids and phase evidence remain in private runner scratch.
"""
from __future__ import annotations
import hashlib,json,os,stat,subprocess,sys,tempfile
from pathlib import Path
from scripts import rc6_ancestor_boundary_contract_v3 as actor
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as catalog
from scripts import rc6_ancestor_boundary_ci_selector_v3 as selector
from scripts import rc6_ancestor_boundary_declaration_quorum_v3 as quorum
from scripts import rc6_ancestor_boundary_node_routes_v3 as routes

MAX_PRIVATE=routes.CONTROL_REPORT_MAX_BYTES
PROFILE_PINS={
    'requirements.lock.txt':'03c171a82143478347887d9967ea9e5a1cb9c5ac',
    'requirements.txt':'0d460c2193e9f4412d5dc216ef9f3325a86c4028',
    '.github/requirements-control-ci.txt':'4ed4fbd2a4a2b1c7f2e72257c4ac4ad6c4f17d36',
    '.github/control-ci-pytest.ini':'a6f2135fcdd0ef65a793db0f1bf0f53aa2130201',
    'scripts/porota_dependency_wheelhouse.py':'f8dce00f0bbb08e317efac818977da7b9fde39f5',
    'scripts/rc6_ci_pytest_identity.py':'a56cbfb189b986288351c4b6a21bf22b22a01f27',
    'scripts/rc6_ci_shard_quorum.py':'d89c57a29dd62a1af75a06c9b6136f417cee5b80',
    'scripts/rc6_ci_sdk_partition.py':'17ce30871e3aa1b6d8a37bff6162685c35b835da',
    'ops/policy/sdk-archive-tests.json':'65860d30afa367498aba3ef79ebb318c7d3c3bcf',
    '_rc6_json_bound.c':'a13eee8d6a1a8e34b77dde05ad4052e6e962567e',
    'scripts/rc6_main_ci_scope.py':'88321928e4ddb4204bf31e68800ee3d4fa19051b',
    'scripts/rc6_dual_suite_plan.py':'fba6372885494b8ad91bd0d9683ac6d5ff7939b4',
    'scripts/rc6_ci_parallel_runner.py':'506e8df5e13e8b52c79e76731e9883258aa51192',
    'ops/policy/rc6-dual-suite-plan-v1.json':'743c244c10f77a845537f61a9e411684284d8ad7',
    '.github/control-ci-scopes.json':'1329d31ed810826a5d89ba3390a44f75fcac8132',
    'ops/policy/test-policy.yaml':'20c3ce3470c3e8e76a54ec6c387e03818ea9ae67',
    'ops/policy/retired-release-tests.json':'ee347ce58f9e6e1af23e2956450cec80df22023c',
    'scripts/rc6_ci_source_product.py':'375e13979a2812469df24cf5d2218ba795c7144b',
}

CURRENT_PLAN_BLOB = "8e8fa60346d1aed5b084c8ec1064c901a33fb37d"

class Hold(ValueError):pass

# A deliberately finite diagnostic vocabulary: no raw exception, traceback,
# pytest nodeid, path, parameter, environment value or test stdout is logged.
_REASON_PREFIX='V3_ROUTE_DIAGNOSTIC_'
_PUBLIC_REASONS=frozenset((
    'CHECKOUT_IDENTITY',
    'CHECKOUT_ROLE',
    'COLLECT_RED',
    'CONFTEST_PARITY',
    'CONTEXT',
    'CONTROL_MAIN_ROLE',
    'CONTROL_PRIOR_PARTITION',
    'CONTROL_PYTHON',
    'DECLARATION_UNKNOWN',
    'EXECUTION_COLLECTION',
    'IDENTITY',
    'LEGACY_DEPENDENCY_NATIVE',
    'LEGACY_FIXTURE_DRIFT',
    'LOG_BOUND',
    'LOG_ROW',
    'NESTED_CONFTEST',
    'OUTPUT_BOUND',
    'PHASE_COUNT',
    'PHASE_DUPLICATE',
    'PHASE_MISSING',
    'PHASE_ROW',
    'PRIVATE_CUSTODY',
    'PRIVATE_DRIFT',
    'PRIVATE_DUPLICATE_KEY',
    'PRIVATE_SHAPE',
    'PROCESS_EXIT',
    'PRODUCT_EXECUTION_IDENTITY',
    'PRODUCT_HISTORICAL_ROLE',
    'PRODUCT_IDENTITY',
    'PRODUCT_RETIREMENT',
    'PRODUCT_ROUTE',
    'PROFILE_SOURCE_PIN',
    'REPORT_SHAPE',
    'ROUTE',
    'SOURCE_AUTHORITY',
    'SOURCE_DRIFT',
    'UNEXPECTED_CONFTEST',
    'UNEXPLAINED_EXIT',
    'REPORT_SETUP','REPORT_PROCESS','REPORT_MISSING_TEST_RED','REPORT_MISSING_COLLECTION_RED',
    'REPORT_MISSING_INTERNAL_RED','REPORT_MISSING_USAGE_RED','REPORT_MISSING_NO_TESTS',
    'REPORT_MISSING_UNKNOWN','REPORT_READ','CONTROL_SCOPE_INVENTORY','CONTROL_SCOPE_WORKFLOW',
    'CONTROL_NODE_ACCOUNTING','PRODUCT_CHECKOUT','PRODUCT_SCOPE_ENV','PRODUCT_SCOPE_RECEIPT',
    'PRODUCT_IDENTITY_REPORT','PRODUCT_NODE_ACCOUNTING','PRODUCT_RETIREMENT_READ','PRODUCT_PARTITION',
    'PRODUCT_TEST_ARGS',
))|frozenset('PARENT_'+code for code in routes.PARENT_ID_REASON_CODES)
_PUBLIC_FOREIGN=frozenset(('CI_CONTROL_SCOPE_INVENTORY_UNVERIFIED',
    'CI_CONTROL_HISTORICAL_GIT_UNVERIFIED','CI_CONTROL_HISTORICAL_WRONG_SOURCE',
    'CI_CONTROL_HISTORICAL_SOURCE_UNVERIFIED','CI_CONTROL_CONFIGURED_MAIN_TEST_MIGRATION_REQUIRED',
    'CI_CONTROL_HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED','CI_CONTROL_HISTORICAL_NODE_COLLECTION_UNVERIFIED',
    'V3_CI_SELECTOR_GIT_UNVERIFIED','V3_CI_SELECTOR_CHECKOUT_DIR','V3_CI_SELECTOR_CHECKOUT_DIRTY',
    'V3_NODE_ROUTE_NODE_LIST','SDK_SCOPE_RECEIPT_MISSING','SDK_SCOPE_RECEIPT_INVALID',
    'SDK_SCOPE_PROVIDER_CREDENTIAL','SDK_SCOPE_INVALID','SOURCE_CHECKOUT_DIRTY',
    'SOURCE_REVISION_MISMATCH','TEST_POLICY_INVALID','DUAL_SUITE_PLAN_MISMATCH'))
_PUBLIC_STAGES=frozenset(('PRODUCT_PREFLIGHT','LEGACY_NATIVE','PROFILE_CHECK','CHECKOUT_CHECK',
    'SOURCE_PINS','SOURCE_AUTHORITY','CURRENT_COLLECTION','IMMUTABLE_COLLECTION',
    'CURRENT_EXECUTION','IMMUTABLE_EXECUTION','EXECUTION_SUMMARY','FINAL_CUSTODY'))

class StageHold(Hold):
    def __init__(self,stage,reason):
        super().__init__(_REASON_PREFIX+'STAGE')
        self.stage=stage
        self.reason=reason


def safe_reason(error):
    # Never stringify arbitrary input or a foreign exception object.
    value=error.args[0] if len(error.args)==1 and type(error.args[0]) is str else None
    if type(error) is Hold and value and value.startswith(_REASON_PREFIX):
        reason=value[len(_REASON_PREFIX):]
        if reason in _PUBLIC_REASONS:return reason
    if isinstance(error,ValueError) and value in _PUBLIC_FOREIGN:return value
    return 'UNEXPECTED'


def hold_marker(error):
    if type(error) is StageHold and type(error.stage) is str and error.stage in _PUBLIC_STAGES:
        reason=error.reason if type(error.reason) is str and error.reason in _PUBLIC_REASONS|_PUBLIC_FOREIGN|{'UNEXPECTED'} else 'UNEXPECTED'
        return 'V3_ROUTE_DIAGNOSTIC_HOLD|stage='+error.stage+'|reason='+reason
    return 'V3_ROUTE_DIAGNOSTIC_HOLD|stage=ENTRY|reason='+safe_reason(error)


def phase(stage,fn,*args,**kwargs):
    # Preserve nested stage only if generated here; exceptions are not
    # admissible receipts, and every phase still fails closed.
    try:return fn(*args,**kwargs)
    except StageHold:raise
    except Exception as exc:
        raise StageHold(stage,safe_reason(exc)) from None

def component(code,fn,*args,**kwargs):
    # Diagnose location without disclosing arbitrary stderr, paths or test
    # parameters. Foreign fixed codes are matched to a finite vocabulary;
    # unknown failures map only to their static component.
    try:return fn(*args,**kwargs)
    except Hold:raise
    except routes.RouteHold as exc:
        value=exc.args[0] if len(exc.args)==1 and type(exc.args[0]) is str else None
        prefix="V3_NODE_ROUTE_PARENT_"
        reason=value[len(prefix):] if value and value.startswith(prefix) else None
        if code in ('PRODUCT_NODE_ACCOUNTING','CONTROL_NODE_ACCOUNTING') and reason in routes.PARENT_ID_REASON_CODES:
            raise Hold(_REASON_PREFIX+'PARENT_'+reason) from None
        raise Hold(_REASON_PREFIX+code) from None
    except Exception:
        raise Hold(_REASON_PREFIX+code) from None


def need(ok,reason):
    if not ok:raise Hold('V3_ROUTE_DIAGNOSTIC_'+reason)


def profile_pins_digest():
    return quorum.digest({"immutable":PROFILE_PINS,"current":{**PROFILE_PINS,catalog.DUAL_PLAN:CURRENT_PLAN_BLOB}})

def checked_profile(root, *, role):
    need(role in ("current","immutable"),"CHECKOUT_ROLE")
    for p,pin in PROFILE_PINS.items():
        raw=catalog._source_bytes(root,p,frozenset(PROFILE_PINS))
        blob=hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()
        need(blob==(CURRENT_PLAN_BLOB if role=="current" and p==catalog.DUAL_PLAN else pin),'PROFILE_SOURCE_PIN')
    for p in ('conftest.py','tests/conftest.py'):
        path=root/p;need(not path.exists() and not path.is_symlink(),'UNEXPECTED_CONFTEST')
    # Every nested tracked conftest must also match both exact source trees.
    tracked=selector._git(root,['ls-files','--stage','--',':(glob)**/conftest.py'])
    rows={}
    for line in tracked.splitlines():
        meta,sep,path=line.partition('\t');need(sep and path.endswith('/conftest.py'),'NESTED_CONFTEST')
        mode,blob,stage=meta.split();need(mode=='100644' and stage=='0' and selector.sha(blob),'NESTED_CONFTEST')
        raw=catalog._source_bytes(root,path,frozenset((path,)))
        need(hashlib.sha1(b'blob '+str(len(raw)).encode()+b'\0'+raw).hexdigest()==blob,'NESTED_CONFTEST')
        rows[path]=blob
    return rows


def private_json(path):
    path=Path(path);st=path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid()
         and stat.S_IMODE(st.st_mode)==0o600 and 0<st.st_size<=MAX_PRIVATE,'PRIVATE_CUSTODY')
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    def stamp(x):return (x.st_dev,x.st_ino,x.st_mode,x.st_uid,x.st_nlink,x.st_size,x.st_mtime_ns,x.st_ctime_ns)
    try:
        need(stamp(os.fstat(fd))==stamp(st),'PRIVATE_DRIFT')
        with os.fdopen(fd,'rb',closefd=False) as reader:raw=reader.read(MAX_PRIVATE+1)
        need(len(raw)==st.st_size and stamp(os.fstat(fd))==stamp(path.lstat())==stamp(st),'PRIVATE_DRIFT')
    finally:os.close(fd)
    def pairs(entries):
        out={}
        for k,v in entries:need(k not in out,'PRIVATE_DUPLICATE_KEY');out[k]=v
        return out
    value=json.loads(raw,object_pairs_hook=pairs);need(type(value) is dict,'PRIVATE_SHAPE');return value


def _legacy_node_digest(node,declared):
    base=quorum.declaration_id(node);need(base in declared,'DECLARATION_UNKNOWN')
    # Hash full parameters, export only fixed pinned source declaration names.
    return {'base':base,'node_sha256':quorum.digest(node)}


def fingerprint_rows(nodes,declared):
    return sorted((_legacy_node_digest(n,declared) for n in nodes),key=lambda row:(row["base"],row["node_sha256"]))


def phase_fingerprint(row,declared):
    node,phase,outcome,xfail=row
    return {**_legacy_node_digest(node,declared),"phase":phase,"outcome":outcome,"xfail":xfail}


def reduce_execution(report,expected,declared):
    expected_set=routes.ids(expected)
    for node in expected:_legacy_node_digest(node,declared)
    need(type(report) is dict and set(report)=={'collected','selected','phases','deselected','collect_errors','logs','exit_code'},'REPORT_SHAPE')
    need(routes.ids(report['collected'])==routes.ids(report['selected'])==expected_set
         and all(type(report[k]) is int and report[k]==0 for k in ('deselected','collect_errors'))
         and type(report['exit_code']) is int and report['exit_code'] in (0,1),'EXECUTION_COLLECTION')
    phases=report['phases'];need(type(phases) is list and 0<len(phases)<=3*len(expected_set),'PHASE_COUNT')
    allowed={'setup','call','teardown'};outcomes={'passed','failed','skipped'};seen={}; failures=[]
    for entry in phases:
        need(type(entry) is list and len(entry)==4 and type(entry[0]) is str and entry[0] in expected_set
             and entry[1] in allowed and entry[2] in outcomes and type(entry[3]) is bool,'PHASE_ROW')
        node,phase,outcome,xfail=entry;key=(node,phase);need(key not in seen,'PHASE_DUPLICATE');seen[key]=(outcome,xfail)
        if outcome!='passed' or xfail:failures.append({**_legacy_node_digest(node,declared),'phase':phase,'outcome':outcome,'xfail':xfail})
    for node in expected:
        setup,call,teardown=(seen.get((node,p)) for p in ('setup','call','teardown'))
        need(setup is not None and teardown is not None and (call is not None or setup[0]!='passed'),'PHASE_MISSING')
    logs=report['logs'];need(type(logs) is list and len(logs)<=10*len(expected_set),'LOG_BOUND')
    for entry in logs:
        need(type(entry) is list and len(entry)==4 and type(entry[0]) is str and entry[0] in expected_set
             and entry[1] in allowed and entry[2] in outcomes and type(entry[3]) is bool,'LOG_ROW')
        node,phase,outcome,xfail=entry
        if (outcome,xfail)!=seen.get((node,phase)) and (outcome!='passed' or xfail):
            failures.append({**_legacy_node_digest(node,declared),'phase':phase,'outcome':outcome,'xfail':xfail,'additional_log':True})
    hard=any(r['outcome']=='failed' and not r['xfail'] for r in failures)
    need((report['exit_code']==0 or bool(failures)) and not (hard and report['exit_code']==0),'UNEXPLAINED_EXIT')
    node_fingerprints=fingerprint_rows(expected_set,declared)
    phase_fingerprints=[phase_fingerprint(r,declared) for r in phases]
    extra_logs=[phase_fingerprint(r,declared) for r in logs]
    return {'selected':len(expected_set),'collection_sha256':quorum.digest(sorted(expected_set)),
            'phase_sha256':quorum.digest(sorted(phases)),
            'node_fingerprints':node_fingerprints,'node_fingerprints_sha256':quorum.digest(node_fingerprints),
            'phase_fingerprints':phase_fingerprints,'phase_fingerprints_sha256':quorum.digest(phase_fingerprints),
            'additional_log_fingerprints':extra_logs,'process_exit_code':report['exit_code'],'failed_or_skipped':failures,
            'state':'OBSERVED_RED' if failures else 'OBSERVED_ALL_PHASES_PASS',**routes.FALSE}


PLUGIN=r'''
import os,json
from _pytest.reports import TestReport
from _pytest.subtests import SubtestReport
C=[];S=[];P=[];L=[];D=0;E=0

def pytest_itemcollected(item): C.append(item.nodeid)
def pytest_collection_finish(session): S.extend(item.nodeid for item in session.items)
def pytest_deselected(items):
    global D;D+=len(items)
def pytest_collectreport(report):
    global E
    if report.failed or report.skipped:E+=1
def pytest_runtest_logreport(report):
    # Native pytest 9.1 subtests also trigger makereport. Count the exact
    # parent TestReport here, preserving all nonpass subtest log evidence.
    global E
    if type(report) is TestReport:
        P.append([report.nodeid,report.when,report.outcome,hasattr(report,'wasxfail')])
    elif type(report) is not SubtestReport:
        E+=1
    if report.outcome!='passed' or hasattr(report,'wasxfail'):L.append([report.nodeid,report.when,report.outcome,hasattr(report,'wasxfail')])
def pytest_sessionfinish(session,exitstatus):
    raw=json.dumps(dict(collected=C,selected=S,phases=P,deselected=D,collect_errors=E,logs=L,exit_code=int(exitstatus)),sort_keys=True,separators=(',',':'),ensure_ascii=True).encode('ascii')
    if len(raw)>32*1024**2:raise ValueError('V3_ROUTE_REPORT_BOUND')
    fd=os.open(os.environ['RC6_V3_ROUTE_REPORT'],os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_WRONLY,0o600)
    with os.fdopen(fd,'wb') as f:f.write(raw)
'''


def plugin_run(root,argv,env,temp,*,collect_only=False):
    def prepare():
        temp.mkdir(mode=0o700);plugin=temp/'rc6_v3_route_plugin.py';plugin.write_text(PLUGIN);plugin.chmod(0o600)
    component('REPORT_SETUP',prepare)
    report=temp/'accounting.json';env=dict(env)
    env['PYTHONPATH']=os.pathsep.join(x for x in (env.get('PYTHONPATH'),str(temp)) if x)
    env['RC6_V3_ROUTE_REPORT']=str(report);env['PYTHONDONTWRITEBYTECODE']='1'
    result=component('REPORT_PROCESS',subprocess.run,[sys.executable,'-B','-m','pytest','-p','rc6_v3_route_plugin',*argv],cwd=root,env=env,
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=900,check=False)
    if not report.is_file() and not report.is_symlink():
        code={1:'REPORT_MISSING_TEST_RED',2:'REPORT_MISSING_COLLECTION_RED',
            3:'REPORT_MISSING_INTERNAL_RED',4:'REPORT_MISSING_USAGE_RED',
            5:'REPORT_MISSING_NO_TESTS'}.get(result.returncode,'REPORT_MISSING_UNKNOWN')
        raise Hold(_REASON_PREFIX+code)
    private=component('REPORT_READ',private_json,report);need(type(private.get('exit_code')) is int and private['exit_code']==result.returncode,'PROCESS_EXIT')
    if collect_only:need(result.returncode==0 and private.get('phases')==private.get('logs')==[] and private.get('collect_errors')==0,'COLLECT_RED')
    return private


def product_env(root,source,tree):
    env=dict(os.environ)
    for k in ('PYTEST_ADDOPTS','PYTEST_PLUGINS','RC6_CI_MODULE_TRACE','RC6_CI_SDK_SCOPE','RC6_CI_SDK_SCOPE_RECEIPT'):env.pop(k,None)
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD='1',RC6_CI_IDENTITY_PROOF='1',RC6_CI_SOURCE_SHA=source,RC6_CI_SOURCE_TREE_SHA=tree)
    return env


def observe_parent_geometry(profile,label,collection):
    need(profile in ("product","control") and label in ("current","immutable"),"IDENTITY")
    stats=routes.parent_geometry(collection,route=profile)
    print("V3_ROUTE_PARENT_GEOMETRY|profile="+profile+"|checkout="+label+
          "|count="+str(stats["count"])+"|max_node_chars="+str(stats["max_node_chars"])+
          "|over_legacy_char_limit="+str(stats["over_legacy_char_limit"])+
          "|no_legacy_separator="+str(stats["no_legacy_separator"]),file=sys.stderr)


def collect_product(root,source,tree,temp,*,label):
    from scripts import rc6_ci_parallel_runner as runner
    from scripts import rc6_ci_sdk_partition as sdk
    from scripts import rc6_dual_suite_plan as dual
    component('PRODUCT_CHECKOUT',runner._verify_checkout,root,source,tree);component('REPORT_SETUP',temp.mkdir,mode=0o700)
    target=temp/'identity.json';env=product_env(root,source,tree)
    env['RC6_CI_MANIFEST_PATH']=str(target);scope=temp/'sdk.json'
    env=component('PRODUCT_SCOPE_ENV',sdk.scope_environment,env,root,'ARCHIVE_DISCOVERY',scope)
    result=plugin_run(root,['-p','scripts.rc6_ci_pytest_identity','-p','no:cacheprovider','--collect-only','-q',*component('PRODUCT_TEST_ARGS',runner._test_args,root)],env,temp/'private',collect_only=True)
    component('PRODUCT_SCOPE_RECEIPT',sdk.verify_scope_receipt,scope,'ARCHIVE_DISCOVERY')
    observed=component('PRODUCT_IDENTITY_REPORT',runner.shards._validate_manifest,component('PRODUCT_IDENTITY_REPORT',private_json,target))
    need(observed['source_sha']==source and observed['source_tree_sha']==tree
         and component('PRODUCT_NODE_ACCOUNTING',routes.parent_ids,result['collected'])==component('PRODUCT_NODE_ACCOUNTING',routes.parent_ids,result['selected'])==component('PRODUCT_NODE_ACCOUNTING',routes.parent_ids,observed['nodeids']) and result['deselected']==0,'PRODUCT_IDENTITY')
    observe_parent_geometry('product',label,result['collected'])
    retired=component('PRODUCT_RETIREMENT_READ',dual.source_engineering_retired,root);all_bases={n.split('[',1)[0] for n in observed['nodeids']}
    need(set(retired)<=all_bases,'PRODUCT_RETIREMENT')
    selected=[n for n in observed['nodeids'] if n.split('[',1)[0] not in set(retired)]
    active,archive,_=component('PRODUCT_PARTITION',sdk.policy_partition,root,observed['nodeids'],selected)
    return selected,set(active),set(archive),retired


def collect_control(root,historical_main,temp,*,label):
    from scripts import rc6_main_ci_scope as scope
    paths,_=component('CONTROL_SCOPE_INVENTORY',scope.control_scope_inventory,root,historical_main);moved=component('CONTROL_SCOPE_WORKFLOW',scope.historical_workflow_cases,root,historical_main,paths)
    config=root/'.github/control-ci-pytest.ini';env=selector.control_child_environment(os.environ)
    # Inject only the exact previously reviewed selector, never a caller value.
    env['RC6_CONTROL_HISTORICAL_NODEIDS']=json.dumps(list(moved))
    args=['-p','no:cacheprovider','-q','--collect-only','--rootdir',str(root),'-c',str(config),'--noconftest','-p','scripts.rc6_main_ci_scope',*paths]
    report=plugin_run(root,args,env,temp,collect_only=True)
    before,after=(component('CONTROL_NODE_ACCOUNTING',routes.parent_ids,report[k],route='control') for k in ('collected','selected'))
    need(before-after==set(moved) and report['deselected']==len(moved),'CONTROL_PRIOR_PARTITION')
    observe_parent_geometry('control',label,report['collected'])
    return report['selected']


def execute_legacy(root,route,source,tree,temp,nodes):
    if route=='product':
        from scripts import rc6_ci_sdk_partition as sdk
        from scripts import rc6_ci_shard_quorum as shards
        temp.mkdir(mode=0o700);env=product_env(root,source,tree)
        scope=temp/'sdk.json';env['RC6_CI_MANIFEST_PATH']=str(temp/'identity.json')
        env=sdk.scope_environment(env,root,'ACTIVE',scope)
        args=['-p','scripts.rc6_ci_pytest_identity','-p','no:cacheprovider','-q','-o','xfail_strict=true','--basetemp='+str(temp/'bt'),'--',*nodes]
        result=plugin_run(root,args,env,temp/'private')
        sdk.verify_scope_receipt(scope,'ACTIVE')
        identity=shards._validate_manifest(private_json(temp/'identity.json'))
        need(identity['source_sha']==source and identity['source_tree_sha']==tree and routes.ids(identity['nodeids'])==routes.ids(nodes),'PRODUCT_EXECUTION_IDENTITY')
        return result
    env=selector.control_child_environment(os.environ)
    return plugin_run(root,['-p','no:cacheprovider','-q','--rootdir',str(root),'-c',str(root/'.github/control-ci-pytest.ini'),'--noconftest',*nodes],env,temp)


def diagnostic_summary(profile,collections,execution,declared):
    need(profile in routes.ROUTES,'ROUTE')
    left,right=(routes.ids(collections[x]) for x in ('current','immutable'))
    return {'schema':'rc6.v3-route-diagnostic.v2','profile':profile,'profile_contract':routes.ROUTES[profile],'state':'SOURCE_ONLY_DIAGNOSTIC_HOLD',
            'declared_count':len(declared),'current_missing_declarations':sorted(set(declared)-{quorum.declaration_id(n) for n in left}),
            'immutable_missing_declarations':sorted(set(declared)-{quorum.declaration_id(n) for n in right}),
            'same_full_node_set':left==right,'current_only':fingerprint_rows(left-right,declared),
            'immutable_only':fingerprint_rows(right-left,declared),
            'current':reduce_execution(execution['current'],collections['current'],declared),
            'immutable':reduce_execution(execution['immutable'],collections['immutable'],declared),**routes.FALSE}


def run_diagnostic(profile, *, current, immutable, historical_main, source, tree, workflow_sha, event, job, run_id, attempt):
    from scripts import rc6_ancestor_boundary_diagnostic_ci_jobs_v3 as diagnostic_jobs
    need(profile in routes.ROUTES and job=={'product':diagnostic_jobs.PRODUCT,'control':diagnostic_jobs.CONTROL}[profile]
         and selector.sha(workflow_sha) and event=='pull_request' and selector.sha(source) and selector.sha(tree)
         and selector.positive(run_id) and type(attempt) is int and attempt==1,'IDENTITY')
    current=selector._exact_dir(current);immutable=selector._exact_dir(immutable)
    need(Path.cwd()==current and current!=immutable and current.parent==immutable.parent,'CHECKOUT_ROLE')
    need(os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'
         and os.environ.get('GITHUB_REPOSITORY')=='mbalbo2023/Porota-trading'
         and not any(os.environ.get(k) for k in selector.HOST_ALIASES+('GH_TOKEN','GITHUB_TOKEN')),'CONTEXT')
    if profile=='product':
        from scripts import rc6_ci_source_product as product
        from scripts import rc6_ci_parallel_runner as runner
        parent=phase("PRODUCT_PREFLIGHT",product.preflight,current,source,tree)
        need(immutable==parent/'legacy','PRODUCT_HISTORICAL_ROLE')
        phase("CHECKOUT_CHECK",runner._verify_checkout,immutable,actor.BASE_SOURCE,actor.BASE_TREE)
        # Exact reviewed old dependencies/native ABI must verify inside old root
        # with the same UID, venv, offline namespace and immutable SDK overlay.
        code='from pathlib import Path;from scripts.rc6_ci_source_product import verify_dependencies,verify_native;verify_dependencies(Path.cwd());verify_native(Path.cwd())'
        rc=phase("LEGACY_NATIVE",subprocess.run,[sys.executable,'-B','-c',code],cwd=immutable,env=dict(os.environ),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=180,check=False)
        need(rc.returncode==0,'LEGACY_DEPENDENCY_NATIVE')
        identify=lambda root,sha,tr:runner._verify_checkout(root,sha,tr)
    else:
        need(sys.version_info[:2]==(3,11) and os.geteuid()!=0
             and not any(os.environ.get(k) for k in ('PYTEST_ADDOPTS','PYTEST_PLUGINS')),'CONTROL_PYTHON')
        historical_main=selector._exact_dir(historical_main)
        need(historical_main.parent==current.parent and historical_main not in (current,immutable),'CONTROL_MAIN_ROLE')
        parent=selector._exact_dir(os.environ.get('RUNNER_TEMP',''))
        def identify(root,sha,tr):need(selector.checkout_identity(root)==(sha,tr),'CHECKOUT_IDENTITY')
    conftest=phase("PROFILE_CHECK",checked_profile,current,role="current");need(conftest==phase("PROFILE_CHECK",checked_profile,immutable,role="immutable"),'CONFTEST_PARITY')
    phase("CHECKOUT_CHECK",identify,current,source,tree);phase("CHECKOUT_CHECK",identify,immutable,actor.BASE_SOURCE,actor.BASE_TREE)
    old_manifest=json.loads((immutable/'ops/policy/retired-workflows.json').read_bytes())
    all_pins=phase("SOURCE_PINS",catalog.legacy_fixture_pins,old_manifest)
    scope_raw=(current/'.github/control-ci-scopes.json').read_bytes()
    plan_raw=(current/'ops/policy/rc6-dual-suite-plan-v1.json').read_bytes()
    sdk_raw=(current/'ops/policy/sdk-archive-tests.json').read_bytes()
    paths=phase("SOURCE_PINS",routes.fixed_routes,scope_raw,plan_raw,sdk_raw)[profile];pins={p:all_pins[p] for p in paths}
    old_sources=phase("SOURCE_PINS",selector.read_partition_sources,immutable,pins);cur_sources=phase("SOURCE_PINS",selector.read_partition_sources,current,pins)
    need(old_sources==cur_sources,'LEGACY_FIXTURE_DRIFT');declared,_=phase("SOURCE_PINS",quorum.declaration_inventory,old_sources,pins)
    from scripts import rc6_workflow_authority_guard as guard
    current_guard=phase("SOURCE_AUTHORITY",guard.verify,current);need(current_guard.get('automatic_go') is False,'SOURCE_AUTHORITY')
    collections={};executions={};parents={}
    with tempfile.TemporaryDirectory(prefix='v3rd-',dir=parent) as work:
        work=Path(work)
        for label,root,sha,tr in (('current',current,source,tree),('immutable',immutable,actor.BASE_SOURCE,actor.BASE_TREE)):
            if profile=='product':
                selected,active,archive,retired=phase(label.upper()+"_COLLECTION",collect_product,root,sha,tr,work/(label+'-collection'),label=label)
                nodes=[n for n in selected if n.partition('::')[0] in paths]
                need(set(nodes)<=active and not set(nodes)&archive and not any(n.split('[',1)[0] in retired for n in nodes),'PRODUCT_ROUTE')
            else:
                selected=phase(label.upper()+"_COLLECTION",collect_control,root,historical_main,work/(label+'-collection'),label=label)
                nodes=[n for n in selected if n.partition('::')[0] in paths]
            routes.ids(nodes);collections[label]=nodes
            parents[label]={'selected_count':len(selected),'selected_sha256':quorum.digest(sorted(selected)),
                            'legacy_declarations_observed':len({quorum.declaration_id(n) for n in nodes})}
            executions[label]=phase(label.upper()+"_EXECUTION",execute_legacy,root,profile,sha,tr,work/(label+'-execution'),nodes)
            phase("CHECKOUT_CHECK",identify,root,sha,tr)
        result=phase("EXECUTION_SUMMARY",diagnostic_summary,profile,collections,executions,declared)
    phase("CHECKOUT_CHECK",identify,current,source,tree);phase("CHECKOUT_CHECK",identify,immutable,actor.BASE_SOURCE,actor.BASE_TREE)
    need(conftest==phase("FINAL_CUSTODY",checked_profile,current,role="current")==phase("FINAL_CUSTODY",checked_profile,immutable,role="immutable"),'CONFTEST_PARITY')
    need(phase("FINAL_CUSTODY",guard.verify,current)==current_guard,'SOURCE_DRIFT')
    return {**result,'candidate_sha':source,'candidate_tree':tree,'immutable_sha':actor.BASE_SOURCE,'immutable_tree':actor.BASE_TREE,
            'run_id':run_id,'run_attempt':attempt,'workflow_sha':workflow_sha,'event':event,'job':job,'source_has_v3_custody':current_guard.get('ancestor_boundary_v3_source_custody') is True,
            'profile_pins_sha256':profile_pins_digest(),'parent_collection':parents}


def main():
    import argparse
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--profile',choices=tuple(routes.ROUTES),required=True)
    p.add_argument('--immutable',type=Path,required=True);p.add_argument('--historical-main',type=Path)
    p.add_argument('--source',required=True);p.add_argument('--tree',required=True);p.add_argument('--workflow-sha',required=True);p.add_argument('--event',required=True);p.add_argument('--job',required=True);p.add_argument('--run-id',type=int,required=True);p.add_argument('--attempt',type=int,required=True)
    a=p.parse_args()
    try:
        value=run_diagnostic(a.profile,current=Path.cwd(),immutable=a.immutable,historical_main=a.historical_main,source=a.source,tree=a.tree,workflow_sha=a.workflow_sha,event=a.event,job=a.job,run_id=a.run_id,attempt=a.attempt)
        raw=selector.canonical(value);need(0<len(raw)<=2*1024*1024,'OUTPUT_BOUND');sys.stdout.write(raw.decode('ascii')+'\n')
    except Exception as exc:
        print(hold_marker(exc),file=sys.stderr);return 2
    return 0

if __name__=='__main__':raise SystemExit(main())
