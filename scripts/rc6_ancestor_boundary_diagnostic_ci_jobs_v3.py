"""Exact additive CI job proposal. Never edits or activates existing CI jobs."""
from copy import deepcopy
from scripts import rc6_ancestor_boundary_ci_constants_v3 as S
from scripts import rc6_ancestor_boundary_contract_v3 as A

PRODUCT='ancestor-boundary-v3-product-route-diagnostic'
CONTROL='ancestor-boundary-v3-control-route-diagnostic'
JOB_KEYS=frozenset((PRODUCT,CONTROL))
OLD_MAIN='5116bd6a51f06c34d5d238bc8ab5fae019e026ee'
PRODUCT_FILE='v3-route-product.json'
CONTROL_FILE='v3-route-control.json'
CUR='.rc6-v3-route-current'
OLD='.rc6-v3-route-v2'
HIST='.rc6-v3-route-history'
PULL_NUMBER=1499
PULL_BRANCH='rc6/323-integracion-unica-fix-forward-20261231'
PULL_ONLY_IF="${{ github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && github.event_name == 'pull_request' && github.event.pull_request.number == 1499 && github.event.pull_request.draft == true && github.event.pull_request.head.repo.id == 1338680554 && github.event.pull_request.head.ref == 'rc6/323-integracion-unica-fix-forward-20261231' && github.event.pull_request.base.ref == 'main' && github.run_attempt == 1 }}"


def need(ok,why):
    if not ok:raise ValueError('V3_DIAGNOSTIC_CI_'+why)


def replace_once(value,old,new):
    need(value.count(old)==1,'EXACT_STEP_SPAN');return value.replace(old,new,1)


def upload(route,file):
    return {'name':'Preserve sanitized route diagnostic (HOLD)','uses':S.UPLOAD,'timeout-minutes':3,
            'with':{'name':'rc6-v3-route-'+route+'-${{ github.run_id }}-${{ github.run_attempt }}',
                    'path':'${{ runner.temp }}/'+file,'if-no-files-found':'error','retention-days':7,'overwrite':False}}


def build_product(base):
    job=deepcopy(base['jobs']['product-source']);job['name']='Observe V3 legacy product routes only (HOLD)';job['permissions']={'contents':'read'};job['if']=PULL_ONLY_IF
    job.pop('outputs');steps=job['steps'];need(len(steps)==4,'PRODUCT_STEPS')
    need(steps[0]['uses']=='actions/checkout@v4' and steps[2]['uses']=='actions/setup-python@v5','PRODUCT_ACTION_PINS')
    steps[0]['uses']=S.CHECKOUT;steps[2]['uses']=S.SETUP
    step=steps[3];need(step['name']=='Execute exact source product quorum in isolated hosted runner','PRODUCT_NAME')
    step['name']='Observe exact legacy product collection/failures in isolated hosted runner (HOLD)'
    r=step['run']
    old='custody_pins=(dd22a1b0761cc4f231813edb6b502d1dd21bb8de 5116bd6a51f06c34d5d238bc8ab5fae019e026ee)'
    r=replace_once(r,old,old[:-1]+' '+A.BASE_SOURCE+')')
    # A shallow source checkout may not transport a disconnected fetched
    # commit/tree during clone. The exact pinned fetches must precede the
    # historical checkout, not follow it. Canonical product remains unchanged.
    old='  "${git_clean[@]}" -C "$target" checkout --detach "$expected_sha"\n'
    r=replace_once(r,old,'')
    old='  "${git_clean[@]}" -C "$target" remote remove origin'
    r=replace_once(r,old,'  "${git_clean[@]}" -C "$target" checkout --detach "$expected_sha"\n'+old)
    old='copy_candidate "$repo" "$scratch/repo" "$sha" "$tree" "${custody_pins[@]}"'
    r=replace_once(r,old,old+'\ncopy_candidate "$repo" "$scratch/legacy" '+A.BASE_SOURCE+' '+A.BASE_TREE+' "${custody_pins[@]}"')
    old='launch offline /usr/bin/cc -O3 -DNDEBUG -nostdlib -Wall -Wextra -shared -fPIC -I"$include" _rc6_json_bound.c -o _rc6_json_bound.so'
    r=replace_once(r,old,old+'\nrepo="$scratch/legacy"\n'+old+'\nrepo="$scratch/repo"')
    old='launch offline "$vpy" -B -m scripts.rc6_ci_source_product --repo "$repo" --source-sha "$sha" --source-tree-sha "$tree"\necho \'PRODUCT_SOURCE_TESTS=EXECUTED|image=NOT_BUILT|artifact=NOT_CREATED|native_FCI=NOT_EXECUTED|runtime=NO_VERIFICADO\' >> "$GITHUB_STEP_SUMMARY"'
    new=('diagnostic="$RUNNER_TEMP/'+PRODUCT_FILE+'"\n'
         'test ! -e "$diagnostic"; test ! -L "$diagnostic"\n'
         'launch offline "$vpy" -B -m scripts.rc6_ancestor_boundary_route_diagnostic_v3 --profile product --immutable "$scratch/legacy" --source "$sha" --tree "$tree" --workflow-sha "$GITHUB_WORKFLOW_SHA" --event "$GITHUB_EVENT_NAME" --job "$GITHUB_JOB" --run-id "$GITHUB_RUN_ID" --attempt "$GITHUB_RUN_ATTEMPT" > "$diagnostic"\n'
         'test -s "$diagnostic"; test "$(stat -c %a "$diagnostic")" = 600\n'
         'echo \'V3_PRODUCT_ROUTE_DIAGNOSTIC=OBSERVATION_ONLY|selector=HOLD|runtime=NO_VERIFICADO\' >> "$GITHUB_STEP_SUMMARY"')
    step['run']=replace_once(r,old,new);steps.append(upload('product',PRODUCT_FILE));return job


def checkout(path,ref):
    return {'name':'Checkout exact '+path,'uses':S.CHECKOUT,'timeout-minutes':5,'with':{'ref':ref,'path':path,'persist-credentials':False,'fetch-depth':1}}


def build_control(base):
    original=base['jobs']['control-source'];need(original['runs-on']=='ubuntu-latest','CONTROL_RUNNER')
    steps=original['steps'];expected_names=['Setup control-plane Python 3.11','Validate pinned control-plane dependencies','Install pinned control-plane test dependencies','Compile control-plane code']
    fixed=[]
    for name in expected_names:
        candidates=[x for x in steps if x.get('name')==name];need(len(candidates)==1,'CONTROL_STEP');step=deepcopy(candidates[0])
        if name==expected_names[0]:
            need(step['uses']=='actions/setup-python@v5' and step['with']['python-version']=='3.11','CONTROL_PYTHON');step['uses']=S.SETUP
            step['with']['cache-dependency-path']=CUR+'/.github/requirements-control-ci.txt'
        else:step['working-directory']=CUR
        fixed.append(step)
    run=('set -Eeuo pipefail\numask 077\n'
         'test "$RUNNER_ENVIRONMENT" = github-hosted\n'
         'sha="$(git rev-parse HEAD)"; tree="$(git rev-parse \'HEAD^{tree}\')"\n'
         'test "$sha" = "$EXPECTED_CANDIDATE_SHA"\n'
         'diagnostic="$RUNNER_TEMP/'+CONTROL_FILE+'"\n'
         'test ! -e "$diagnostic"; test ! -L "$diagnostic"\n'
         'python -B -m scripts.rc6_ancestor_boundary_route_diagnostic_v3 --profile control --immutable "$GITHUB_WORKSPACE/'+OLD+'" --historical-main "$GITHUB_WORKSPACE/'+HIST+'" --source "$sha" --tree "$tree" --workflow-sha "$GITHUB_WORKFLOW_SHA" --event "$GITHUB_EVENT_NAME" --job "$GITHUB_JOB" --run-id "$GITHUB_RUN_ID" --attempt "$GITHUB_RUN_ATTEMPT" > "$diagnostic"\n'
         'test -s "$diagnostic"; test "$(stat -c %a "$diagnostic")" = 600\n'
         'echo \'V3_CONTROL_ROUTE_DIAGNOSTIC=OBSERVATION_ONLY|selector=HOLD|runtime=NO_VERIFICADO\' >> "$GITHUB_STEP_SUMMARY"\n')
    return {'name':'Observe V3 legacy control routes only (HOLD)','if':PULL_ONLY_IF,'runs-on':original['runs-on'],'needs':'infrastructure','timeout-minutes':35,
            'permissions':{'contents':'read'},'env':{'EXPECTED_CANDIDATE_SHA':S.REFERENCE,'PYTHONDONTWRITEBYTECODE':'1'},
            'steps':[checkout(CUR,'${{ env.EXPECTED_CANDIDATE_SHA }}'),checkout(OLD,A.BASE_SOURCE),checkout(HIST,OLD_MAIN),*fixed,
                {'name':'Observe exact legacy control collection/failures (HOLD)','shell':'bash','working-directory':CUR,'timeout-minutes':25,'run':run},upload('control',CONTROL_FILE)]}


def diagnostic_jobs(base):
    need(type(base) is dict and S.digest(base)==S.PREVIOUS_CI_SEMANTIC_SHA256,'PREVIOUS_CI_PIN')
    return {PRODUCT:build_product(base),CONTROL:build_control(base)}


def additive_workflow(base):
    jobs=diagnostic_jobs(base);new=deepcopy(base);need(not JOB_KEYS&set(new['jobs']),'JOB_EXISTS');new['jobs'].update(jobs);return new


def project_diagnostics(proposed):
    new=deepcopy(proposed)
    try:removed={key:new['jobs'].pop(key) for key in JOB_KEYS}
    except (KeyError,TypeError):raise ValueError('V3_DIAGNOSTIC_CI_JOB_MISSING') from None
    need(removed==diagnostic_jobs(new) and S.canonical(proposed)==S.canonical(additive_workflow(new)),'ADDITIVE_DRIFT');return new
