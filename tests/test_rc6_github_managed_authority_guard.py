"""Managed source authority: exact protected main, no runtime admission claim."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest
import yaml

from scripts import rc6_workflow_authority_guard as guard
from tests.test_rc6_workflow_authority_guard import repo

ROOT=Path(__file__).resolve().parents[1]
PRE='porota-predeploy-v2.yml'
PROM='porota-deploy-v2-promote-production.yml'
BASE=("github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && "
      "github.ref == 'refs/heads/main' && github.ref_protected == true && github.event_name == 'workflow_dispatch' && "
      "github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && "
      "github.run_attempt == 1 && inputs.candidate_sha == github.sha")
FOLLOW=BASE+" && needs.admit.result == 'success'"
STR={'type':'string','required':True,'description':'Synthetic exact coordinate'}
CONTROL='python3 -B -m scripts.rc6_managed_release control --candidate-sha "$CANDIDATE_SHA" --ci-run-id "$CI_RUN_ID" --predeploy-run-id "$GITHUB_RUN_ID" --output "$RUNNER_TEMP/managed-ci.json"'
ACQUIRE='python3 -B -m scripts.rc6_managed_release acquire --directory "$RUNNER_TEMP/porota/release" --candidate-sha "$CANDIDATE_SHA" --ci-run-id "$CI_RUN_ID" --predeploy-run-id "$PREDEPLOY_RUN_ID" --artifact-id "$ARTIFACT_ID" --artifact-digest "$ARTIFACT_DIGEST"'
PREVIOUS={PRE:'94e3ff5a844038b6f8a718a270f1d88297f8f44220cf675f725e83e860a50698',
          PROM:'f00b69c972bf1cb19d80fce6ff163bf62360ca991cee4c942bed56bd01d0cd39'}


def test_managed_exact_mode_is_explicit_only(repo,monkeypatch):
    path=repo/'ops/policy/porota-policy.yaml';policy=guard._yaml(path)
    policy['deployment'].update(release_authority_state='CONFIGURED_MAIN',canonical_release_ref='main',release_provenance_mode='GITHUB_MANAGED_V1')
    path.write_text(yaml.safe_dump(policy,sort_keys=False))
    # The exact predecessor's still-disabled YAML is not a managed topology.
    # Independently retain the missing managed-revision denial, even when the
    # sealed current V3 source guard rejects the predecessor fixture earlier.
    manifest=json.loads((repo/"ops/policy/retired-workflows.json").read_text())
    with pytest.raises(guard.WorkflowAuthorityRed,match='MANAGED_REVISION_INVALID'):
        guard._managed_revision_row(manifest)
    expected=('V3_CUSTODY_PAIR' if guard.ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION_SHA256 is not None
              else 'MANAGED_REVISION')
    with pytest.raises(guard.WorkflowAuthorityRed,match=expected):
        guard.verify(repo)


def test_managed_source_scope_gate_exact_contract():
    assert guard.MANAGED_MAIN_GATE==BASE
    assert guard.MANAGED_FOLLOW_GATE==FOLLOW


def _command(name, cmd, extra=False):
    env={"GH_TOKEN":"${{ github.token }}","CANDIDATE_SHA":"${{ inputs.candidate_sha }}","CI_RUN_ID":"${{ inputs.ci_run_id }}"}
    lines=["set -Eeuo pipefail",'test "$RUNNER_ENVIRONMENT" = github-hosted',
           'test "$(git rev-parse HEAD)" = "$CANDIDATE_SHA"',cmd]
    if extra:
        lines.append('echo "receipt=$(jq -c . "$RUNNER_TEMP/managed-ci.json")" >> "$GITHUB_OUTPUT"')
    else:
        env.update({key.upper():"${{ inputs."+key+" }}" for key in ("predeploy_run_id","artifact_id","artifact_digest")})
    return {"name":name,"env":env,"run":"\n".join(lines)}


def _checkout(name):
    return {"name":name,"uses":"actions/checkout@"+"a"*40,
            "timeout-minutes":5,"with":{"persist-credentials":False,"ref":"${{ github.sha }}","fetch-depth":1}}


def _job(name, condition, steps, timeout=60, **kwargs):
    return {"name":name,"if":"${{ "+condition+" }}","runs-on":"ubuntu-24.04",
            "timeout-minutes":timeout,"steps":steps,**kwargs}


def _docs():
    def outer(pre):
        keys=("candidate_sha","base_sha","ci_run_id") if pre else ("candidate_sha","ci_run_id","predeploy_run_id","artifact_id","artifact_digest")
        return {"name":"Synthetic structure, nonexecuted","on":{"workflow_dispatch":{"inputs":{key:deepcopy(STR) for key in keys}}},
                "permissions":{"contents":"read","actions":"read"},
                "concurrency":{"group":"porota-predeploy-v2-managed-${{ github.run_id }}" if pre else guard.MUTEX,"cancel-in-progress":False},
                "jobs":{}}
    def admit(pre):
        step=_command("Verify exact protected-main CI quorum" if pre else "Verify exact immutable Predeploy artifact",
                      CONTROL if pre else ACQUIRE,pre)
        extra={}
        if pre:
            step["id"]="control"
            extra["outputs"]={"receipt":"${{ steps.control.outputs.receipt }}"}
        return _job("Managed protected-main CI admission" if pre else "Managed exact artifact admission",
                    BASE,[_checkout("Checkout exact reviewed main"),step],permissions={"contents":"read","actions":"read"},**extra)
    pre=outer(True)
    steps=[{"name":name,"run":"true"} for name in guard.MANAGED_PREDEPLOY_STEPS]
    steps[0]=_checkout(guard.MANAGED_PREDEPLOY_STEPS[0])
    for i in (*range(7,14),19,20,21):
        steps[i]["if"]="${{ steps.impact.outputs.classification == 'APPLICATION_RELEASE' }}"
    for i in (14,15):
        steps[i]["continue-on-error"]=True
    steps[12]["run"]='printf "%s\\n" "$MANAGED_CI_RECEIPT" > "$STAGE/managed-ci.json"\nchmod 0444 "$STAGE/managed-ci.json"\ntrue --mount "type=bind,src=$STAGE/managed-ci.json,dst=/run/rc6-managed-ci.json,readonly" --managed-ci-receipt /run/rc6-managed-ci.json'
    pre["jobs"]={"admit":admit(True),"artifact-gate":_job("Exact artifact predeploy gate",FOLLOW,steps,needs="admit",env={"MANAGED_CI_RECEIPT":"${{ needs.admit.outputs.receipt }}"}),
        "release-evidence-required":_job("RC6 required release evidence (offhost)","always()",[{"name":"Require the evidence appropriate to the verified change","env":{"ADMISSION_RESULT":"${{ needs.admit.result }}","RESULT":"${{ needs.artifact-gate.result }}"},"run":'test "$ADMISSION_RESULT" = success\ntest "$RESULT" = success'}],timeout=2,needs=["admit","artifact-gate"])}
    prom=outer(False)
    steps=[{"name":name,"run":"true"} for name in guard.MANAGED_PROMOTE_STEPS]
    steps[0]=_checkout(guard.MANAGED_PROMOTE_STEPS[0])
    steps[1]=_command(guard.MANAGED_PROMOTE_STEPS[1],ACQUIRE)
    for i in (4,5):
        steps[i]["if"]="${{ steps.iol.outputs.installed == 'true' }}"
    for i in range(6,len(steps)):
        steps[i]["if"]="${{ always() }}"
    for i in (8,9):
        steps[i]["continue-on-error"]=True
    for step in steps:
        if ("PROMOTE","promote",step["name"]) in guard.HOST_STEPS:
            step["env"]={key:"${{ secrets."+alias+" }}" for key,alias in {**guard.PRODUCTION_HOST_SECRET_MAP,**guard.PROMOTE_IDENTITY_SECRET_MAP}.items()}
    steps[2]["env"]["OPERATION"]="deploy"
    steps[2]["run"]="python -m scripts.porota_actions_host deploy"
    steps[6].setdefault("env",{})["OPERATION"]="deploy"
    steps[6]["run"]="python -m scripts.porota_actions_host audit-promotion"
    prom["jobs"]={"admit":admit(False),"promote":_job("Promote the tested artifact and verify runtime",FOLLOW,steps,needs="admit",environment="production")}
    return pre,prom


def test_exact_synthetic_managed_topology():
    pre,prom=_docs()
    guard._managed_role("EXACT_PREDEPLOY",pre)
    guard._managed_role("PROMOTE",prom)


@pytest.mark.parametrize("target,mutate,code",[
    (0,lambda d:d["on"].update(push={}),"MANAGED_EVENT"),
    (0,lambda d:d["on"]["workflow_dispatch"]["inputs"].update(migrate=STR),"MANAGED_INPUT"),
    (0,lambda d:d["jobs"]["admit"].update(environment="production"),"MANAGED_ENVIRONMENT"),
    (0,lambda d:d["jobs"]["admit"]["permissions"].update(contents="write"),"MANAGED_PERMISSION"),
    (0,lambda d:d["jobs"]["admit"].update({"if":"true"}),"MANAGED_MAIN_GATE"),
    (0,lambda d:d["jobs"]["artifact-gate"].update(needs=[]),"MANAGED_DEPENDENCY"),
    (0,lambda d:d["jobs"]["artifact-gate"]["env"].update(MANAGED_CI_RECEIPT="self"),"MANAGED_CI_RECEIPT"),
    (0,lambda d:d["jobs"]["artifact-gate"]["steps"][12].update(run="true"),"MANAGED_CI_RECEIPT"),
    (0,lambda d:d["jobs"]["artifact-gate"]["steps"][12].update({"continue-on-error":True}),"MANAGED_REQUIRED_STEP_NONFATAL"),
    (0,lambda d:d["jobs"]["artifact-gate"]["steps"][19].update({"if":"false"}),"MANAGED_REQUIRED_STEP_CONDITION"),
    (0,lambda d:d["jobs"]["artifact-gate"]["steps"].pop(13),"MANAGED_STEP_SET"),
    (0,lambda d:d["jobs"]["admit"]["steps"][0].update(uses="actions/checkout@v6"),"MANAGED_ACTION_PIN"),
    (0,lambda d:d["jobs"]["admit"]["steps"][0]["with"].update({"persist-credentials":True}),"MANAGED_CHECKOUT"),
    (0,lambda d:d["jobs"]["admit"]["steps"][0]["with"].update({"fetch-depth":0}),"MANAGED_CHECKOUT"),
    (1,lambda d:d["jobs"]["promote"]["steps"][0].update({"timeout-minutes":30}),"MANAGED_CHECKOUT"),
    (0,lambda d:d["jobs"]["admit"]["steps"][1]["env"].update(CI_RUN_ID="123"),"MANAGED_ADMISSION_COORDINATES"),
    (0,lambda d:d["jobs"]["admit"]["steps"][1].update(run="true"),"MANAGED_ADMISSION_COMMAND"),
    (0,lambda d:d["jobs"]["release-evidence-required"]["steps"][0].update(run='test "$RESULT" = success'),"MANAGED_SUMMARY"),
    (1,lambda d:d["concurrency"].update({"cancel-in-progress":True}),"MANAGED_MUTEX"),
    (1,lambda d:d["jobs"]["promote"].update(environment="staging"),"MANAGED_ENVIRONMENT"),
    (1,lambda d:d["jobs"]["promote"]["steps"][1].update(run="true"),"MANAGED_ADMISSION_COMMAND"),
    (1,lambda d:d["jobs"]["promote"]["steps"][2]["env"].update(OPERATION="migrate"),"MANAGED_DEPLOY_ONLY"),
    (1,lambda d:d["jobs"]["promote"]["steps"][2]["env"].update({next(iter(guard.PRODUCTION_HOST_SECRET_MAP)):"${{ secrets.LEGACY }}"}),"MANAGED_HOST_SECRET_SCOPE"),
])
def test_managed_semantic_mutations_fail(target,mutate,code):
    doc=_docs()[target]
    mutate(doc)
    with pytest.raises(guard.WorkflowAuthorityRed,match=code):
        guard._managed_role(("EXACT_PREDEPLOY","PROMOTE")[target],doc)


def test_reject_unpinned_managed_revision(repo):
    path=repo/"ops/policy/retired-workflows.json"
    manifest=json.loads(path.read_text())
    manifest[guard.MANAGED_REVISION]={"schema":"rc6.github-managed-release-workflow-revision.v1"}
    with pytest.raises(guard.WorkflowAuthorityRed,match="MANAGED_REVISION_INVALID"):
        guard._managed_revision_row(manifest)
