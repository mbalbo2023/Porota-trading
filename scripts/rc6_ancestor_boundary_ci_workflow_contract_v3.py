"""Pure V3 additive source CI workflow contract, independent from its executors."""
from copy import deepcopy
import hashlib
from scripts import rc6_ancestor_boundary_contract_v3 as actor
from scripts.rc6_ancestor_boundary_ci_constants_v3 import (
    JOB, CURRENT_DIR, HISTORICAL_DIR, WITNESS_FILE, PREVIOUS_CI_SHA256,
    PREVIOUS_CI_SEMANTIC_SHA256, CHECKOUT, SETUP, UPLOAD, REFERENCE,
    FALSE_FIELDS, Hold, need, canonical, digest,
)

def workflow_job():
    e=lambda x:"${{ "+x+" }}"
    checkout=lambda ref,path:{"name":"Checkout exact "+path,"uses":CHECKOUT,"timeout-minutes":5,
        "with":{"ref":ref,"path":path,"fetch-depth":1,"persist-credentials":False}}
    return {"name":"V3 exact immutable V2 and current selector witness (source only)","needs":"infrastructure",
        "runs-on":"ubuntu-24.04","timeout-minutes":35,"permissions":{"contents":"read"},
        "env":{"EXPECTED_CANDIDATE_SHA":REFERENCE,"PYTHONDONTWRITEBYTECODE":"1"},
        "outputs":{"source_sha":e("steps.witness.outputs.source_sha"),"source_tree":e("steps.witness.outputs.source_tree"),
                   "witness_sha256":e("steps.witness.outputs.witness_sha256"),"artifact_id":e("steps.archive.outputs.artifact-id"),
                   "artifact_digest":e("steps.archive.outputs.artifact-digest")},
        "steps":[checkout(e("env.EXPECTED_CANDIDATE_SHA"),CURRENT_DIR),checkout(actor.BASE_SOURCE,HISTORICAL_DIR),
            {"name":"Select reviewed Python","uses":SETUP,"timeout-minutes":3,"with":{"python-version":"3.12.16"}},
            {"name":"Install pinned control dependencies","working-directory":CURRENT_DIR,"shell":"bash","timeout-minutes":4,
             "run":"set -Eeuo pipefail\npython3 -B -m scripts.rc6_main_ci_scope validate-control-deps\npython3 -m pip install --disable-pip-version-check -r .github/requirements-control-ci.txt\n"},
            {"name":"Run both exact source fixture partitions","working-directory":CURRENT_DIR,"shell":"bash","timeout-minutes":20,
             "id":"witness","run":"set -Eeuo pipefail\npython3 -B -m scripts.rc6_ancestor_boundary_ci_selector_v3\n"},
            {"name":"Preserve sanitized non-authorizing selector witness","uses":UPLOAD,"timeout-minutes":3,"id":"archive",
             "with":{"name":"rc6-ancestor-boundary-v3-ci-witness-"+e("github.run_id")+"-"+e("github.run_attempt"),
                     "path":e("runner.temp")+"/"+WITNESS_FILE,"if-no-files-found":"error","retention-days":7,"overwrite":False}}]}


def extend_ci_workflow(base):
    """Only additive witness + aggregate gate; no old job or product selector removal."""
    need(type(base) is dict and digest(base)==PREVIOUS_CI_SEMANTIC_SHA256,"PREVIOUS_CI_PIN")
    new=deepcopy(base); jobs=new["jobs"]; need(JOB not in jobs,"JOB_EXISTS")
    jobs[JOB]=workflow_job()
    from scripts import rc6_ancestor_boundary_diagnostic_ci_jobs_v3 as diagnostics
    need(not diagnostics.JOB_KEYS & set(jobs),"DIAGNOSTIC_JOB_EXISTS")
    jobs.update(diagnostics.diagnostic_jobs(base))
    from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as prior
    need(prior.JOB not in jobs,"PRIOR_RECEIPT_JOB_EXISTS")
    jobs[prior.JOB]=prior.job()
    app=jobs["application"]
    app["needs"].append(JOB)
    step=app["steps"][0]; step["env"].update({"V3_SELECTOR_RESULT":"${{ needs['"+JOB+"'].result }}",
        "V3_SELECTOR_SHA":"${{ needs['"+JOB+"'].outputs.source_sha }}",
        "V3_SELECTOR_TREE":"${{ needs['"+JOB+"'].outputs.source_tree }}",
        "V3_SELECTOR_WITNESS_SHA256":"${{ needs['"+JOB+"'].outputs.witness_sha256 }}",
        "V3_SELECTOR_ARTIFACT_ID":"${{ needs['"+JOB+"'].outputs.artifact_id }}",
        "V3_SELECTOR_ARTIFACT_DIGEST":"${{ needs['"+JOB+"'].outputs.artifact_digest }}"})
    marker='echo \'SOURCE_REGRESSION_QUORUM=GREEN|release=NO_VERIFICADO|runtime=NO_VERIFICADO\''
    addition=('test "$V3_SELECTOR_RESULT" = success\n'
        'test "$V3_SELECTOR_SHA" = "$EXPECTED_SHA"\n'
        'test "$V3_SELECTOR_TREE" = "$PRODUCT_TREE"\n'
        '[[ "$V3_SELECTOR_WITNESS_SHA256" =~ ^[0-9a-f]{64}$ ]]\n'
        '[[ "$V3_SELECTOR_ARTIFACT_ID" =~ ^[1-9][0-9]*$ ]]\n'
        '[[ "$V3_SELECTOR_ARTIFACT_DIGEST" =~ ^[0-9a-f]{64}$ ]]\n')
    need(step["run"].count(marker)==1,"AGGREGATE_MARKER")
    step["run"]=step["run"].replace(marker,addition+marker)
    return new


def project_previous_ci_bytes(raw):
    """Reconstruct old raw workflow EXACTLY by removing only fixed additive spans."""
    need(type(raw) is bytes and 0<len(raw)<=2*1024*1024,"CI_RAW_BOUND")
    from scripts import rc6_a14_ci_workflow_transition as a14
    if a14.digest(raw)==a14.NEW_RAW:
        raw=a14.project_raw(raw)
    try:
        text=raw.decode("utf-8","strict")
        start="  "+JOB+":\n"; end="  application:\n"
        need(text.count(start)==1 and text.count(end)==1 and text.index(start)<text.index(end),"CI_RAW_JOB")
        prefix,tail=text.split(start,1); _,suffix=tail.split(end,1); text=prefix+end+suffix
        needs="    needs: [infrastructure, product-source, control-source, "+JOB+"]\n"
        need(text.count(needs)==1,"CI_RAW_NEEDS");text=text.replace(needs,"    needs: [infrastructure, product-source, control-source]\n")
        lines=text.splitlines(keepends=True)
        expected_env=("V3_SELECTOR_RESULT","V3_SELECTOR_SHA","V3_SELECTOR_TREE","V3_SELECTOR_WITNESS_SHA256","V3_SELECTOR_ARTIFACT_ID","V3_SELECTOR_ARTIFACT_DIGEST")
        for key in expected_env:need(sum(line.startswith("          "+key+": ") for line in lines)==1,"CI_RAW_ENV")
        filtered=[line for line in lines if not any(line.startswith("          "+key+": ") for key in expected_env)
                  and not line.startswith(('          test "$V3_SELECTOR_', '          [[ "$V3_SELECTOR_'))]
        need(len(lines)-len(filtered)==12,"CI_RAW_AGGREGATE")
        previous="".join(filtered).encode("utf-8");need(hashlib.sha256(previous).hexdigest()==PREVIOUS_CI_SHA256,"CI_OLD_RAW_PIN")
        return previous
    except (UnicodeError,ValueError):raise Hold("V3_CI_SELECTOR_CI_RAW_UNVERIFIED") from None


def project_previous_ci(proposed):
    """Only remove the exact witness role/additional aggregate clauses, bind full old digest."""
    need(type(proposed) is dict,"CI_EXTENSION_SHAPE")
    from scripts import rc6_a14_ci_workflow_transition as a14
    if a14.semantic(proposed)==a14.NEW_SEM:
        proposed=a14.project_semantic(proposed)
    base=deepcopy(proposed)
    try:
        jobs=base["jobs"]; need(jobs.pop(JOB)==workflow_job(),"CI_JOB_DRIFT")
        from scripts import rc6_ancestor_boundary_diagnostic_ci_jobs_v3 as diagnostics
        observed_diagnostics={key:jobs.pop(key) for key in diagnostics.JOB_KEYS}
        from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as prior
        need(jobs.pop(prior.JOB)==prior.job(),"PRIOR_RECEIPT_JOB_DRIFT")
        app=jobs["application"]; need(type(app["needs"]) is list and app["needs"].count(JOB)==1 and app["needs"][-1]==JOB,"CI_DEPENDENCY_DRIFT")
        app["needs"].pop()
        step=app["steps"][0]
        for key in ("V3_SELECTOR_RESULT","V3_SELECTOR_SHA","V3_SELECTOR_TREE","V3_SELECTOR_WITNESS_SHA256","V3_SELECTOR_ARTIFACT_ID","V3_SELECTOR_ARTIFACT_DIGEST"):
            del step["env"][key]
        new_run=step["run"].splitlines(keepends=True)
        step["run"]="".join(line for line in new_run if not line.startswith(('test "$V3_SELECTOR_', '[[ "$V3_SELECTOR_')))
        need(digest(base)==PREVIOUS_CI_SEMANTIC_SHA256,"PREVIOUS_CI_PIN")
        need(observed_diagnostics==diagnostics.diagnostic_jobs(base),"DIAGNOSTIC_JOB_DRIFT")
        need(canonical(extend_ci_workflow(base))==canonical(proposed),"CI_EXTENSION_DRIFT")
        return base
    except (KeyError,TypeError,IndexError,ValueError):raise Hold("V3_CI_SELECTOR_CI_EXTENSION_UNVERIFIED") from None


def verify_ci_extension(base, proposed):
    from scripts import rc6_a14_ci_workflow_transition as a14
    if a14.semantic(proposed)==a14.NEW_SEM:
        proposed=a14.project_semantic(proposed)
    need(canonical(proposed)==canonical(extend_ci_workflow(base)),"CI_EXTENSION_DRIFT")
    return {"state":"ADDITIVE_CI_WITNESS_SOURCE_MATCH_ONLY",**dict.fromkeys(FALSE_FIELDS,False)}

