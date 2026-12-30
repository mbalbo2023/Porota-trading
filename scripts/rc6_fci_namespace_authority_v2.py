"""Distinct, one-shot FCI metadata successor; never a deploy/audit authority.

Admits only independently authenticated original physical failure plus exactly
the consumed failed FCI one-shot. No previous lease, release, refresh, archive
or automatic GO authority can be reused.
"""
from copy import deepcopy
import json
import os
from pathlib import Path

from scripts import rc6_fci_namespace_authority as previous
from scripts import rc6_fci_namespace_admission as admission
from scripts import rc6_managed_release as managed

BASE_SOURCE = "3412b640c3f66d0fbd5affb0a4bf507faa1a8640"
BASE_TREE = "aa36315549252b2939338fc7acecc0fb9bae612d"
REVISION = "github_managed_exact_fci_namespace_diagnostic_v2_successor_20261230"
SCHEMA = "rc6.github-managed-exact-fci-namespace-diagnostic-successor.v2"
ROLE = "EXACT_FAILED_PHYSICAL_FCI_NAMESPACE_METADATA_ONLY_V2"
NAME = "RC6 #323 FCI namespace diagnostic V2"
FILENAME = "rc6-fci-namespace-diagnostic-v2.yml"
WORKFLOW = ".github/workflows/" + FILENAME
WORKFLOW_REF = managed.REPO + "/" + WORKFLOW + "@refs/heads/main"
FCI_PIN = "ebb3341fb6435bb08ecbf7a6f682606ab2bd66f00268d572b72a16781a542d72"
SCHEDULE_REV = "github_managed_predeploy_schedule_diagnostic_successor_20261230"
SCHEDULE_PIN = previous.PREVIOUS_SCHEDULE
ORIGINAL = deepcopy(previous.ORIGINAL)
PRIOR_FIXTURES = {
    "tests/test_rc6_workflow_authority_guard.py": "f744639fd00a6c85874e3c908c05b2df3018cbdef4dcc152ed99aabd298f61dd",
    "tests/test_rc6_control_provenance_canary.py": "bd271c27c1c11dd02b9fb3c9580993ff6c1ebfdfa2b6b07396a0ad5209fa524a",
    "tests/test_rc6_ci_schedule_diagnostic_authority.py": "c4d22146db142d1b450c5a57e1a81c5da01021d9a446f7695db2b667e01ad3ca",
    "tests/test_rc6_main_transition_guard.py": "e9291b256b2d9e98e649600bc1fe272ca992211aa4547455c4705a1e10c8b710",
}
PRIOR_PLAN_PIN = "33de307fb393872e09c1950ae5106ffcd24f11f6e5e2f015e416347f5c239bdd"
PLAN = "ops/policy/rc6-dual-suite-plan-v1.json"
NEW_PATHS = frozenset({
    WORKFLOW,
    "scripts/rc6_fci_namespace_authority_v2.py",
    "scripts/rc6_fci_namespace_workflow_v2.py",
    "scripts/rc6_fci_namespace_transport_v2.py",
    "scripts/rc6_fci_namespace_host_v2.py",
    "scripts/rc6_fci_namespace_failure_v2.py",
    "scripts/rc6_current_metadata_devnull.py",
    "tests/test_rc6_fci_namespace_authority_v2.py",
    "tests/test_rc6_fci_namespace_actor_transport_v2.py",
    "tests/test_rc6_fci_namespace_failure_v2.py",
    "tests/test_rc6_current_metadata_devnull.py",
})
PREVIOUS_RUN=52774632948
PREVIOUS_WORKFLOW_ID=474470330
PREVIOUS_ADMIT_JOB=163347905403
PREVIOUS_OBSERVE_JOB=163349401396
PREVIOUS_FAILURE={
    "run_id":PREVIOUS_RUN,"workflow_id":PREVIOUS_WORKFLOW_ID,"run_attempt":1,"run_number":1,
    "source_sha":BASE_SOURCE,"source_tree":BASE_TREE,"conclusion":"failure",
    "admit_job_id":PREVIOUS_ADMIT_JOB,"admit_conclusion":"success",
    "observe_job_id":PREVIOUS_OBSERVE_JOB,"observe_conclusion":"failure",
    "refresh_step":6,"refresh_conclusion":"success","observe_step":7,"observe_step_conclusion":"failure",
    "upload_step":8,"upload_conclusion":"failure","artifact_count":0,
    "run_created_at":"2026-12-30T14:53:56Z","run_started_at":"2026-12-30T14:53:56Z",
    "run_updated_at":"2026-12-30T14:59:17Z",
    "observe_started_at":"2026-12-30T14:59:13Z","observe_completed_at":"2026-12-30T14:59:15Z",
}
FALSE_FIELDS = previous.FALSE_FIELDS | {
    "integral_audit_authority", "rearm_authority", "provider_authority",
    "continuous_liveness_authority", "calendar_approval_authority",
    "historical_hash_custody", "retired_reclaim_authority",
}
ENV = {**previous.ENV, "GITHUB_WORKFLOW_REF": WORKFLOW_REF}
SCOPE = ["FCI_NAMESPACE_METADATA_ONLY"]
Hold = previous.Hold
digest_row = previous.digest_row


def need(ok, reason):
    if not ok:
        raise Hold("FCI_NAMESPACE_V2_AUTHORITY_" + reason)


def expected_workflow():
    """Exact distinct workflow shape for later review; not deployed."""
    w = json.loads(json.dumps(previous.expected_workflow()))
    w["name"] = NAME
    for job in w["jobs"].values():
        for st in job["steps"]:
            if st.get("uses", "").startswith("actions/checkout@"):
                old = st["with"]["path"]
                if old == ".rc6-fci-control":
                    st["with"]["path"] = ".rc6-fci-v2-control"
                elif old == ".rc6-fci-historical":
                    st["with"]["path"] = ".rc6-fci-v2-historical"
                else:
                    raise Hold("FCI_NAMESPACE_V2_AUTHORITY_CHECKOUT_PATH")
            if "working-directory" in st:
                need(st["working-directory"] == ".rc6-fci-control", "WORKDIR")
                st["working-directory"] = ".rc6-fci-v2-control"
            if st.get("run", "").startswith("set -Eeuo pipefail\npython3 -B -m scripts.rc6_fci_namespace_workflow "):
                old = st["run"].split()[-1]
                need(old in {"admit","refresh","observe"}, "MODE")
                st["run"] = ("set -Eeuo pipefail\npython3 -B -m "
                             "scripts.rc6_fci_namespace_workflow_v2 " + old + "\n")
                if old == "refresh":
                    st["env"] = {"GITHUB_TOKEN":"${{ github.token }}",
                                 "RC6_FCI_V2_ADMIT_PROOF":"${{ needs.admit.outputs.proof }}"}
    admit, observe = w["jobs"]["admit"], w["jobs"]["observe"]
    admit["name"] = "Authenticate exact failed physical receipt without host secrets"
    observe["name"] = "Fixed FCI namespace V2 metadata only"
    observe["steps"][-2]["name"] = "Observe exact FCI namespace V2 without mutation"
    # A launcher-typed HOLD is a failure receipt, never a successful observation.
    # An earlier workflow checkout/setup failure may produce no receipt; the
    # independently authenticated job/step metadata then remains only source.
    admit_upload=deepcopy(observe["steps"][-1])
    admit_upload["name"]="Preserve sanitized admission HOLD only"
    admit_upload["if"]="failure()"
    admit_upload["with"].update({
        "name":"rc6-fci-namespace-v2-admit-hold-${{ github.run_id }}-${{ github.run_attempt }}",
        "path":"${{ runner.temp }}/rc6-fci-namespace-v2-admit-hold.json",
    })
    admit["steps"].append(admit_upload)
    observe["steps"][-1]["with"].update({
        "name":"rc6-fci-namespace-v2-${{ github.run_id }}-${{ github.run_attempt }}",
        "path":"${{ runner.temp }}/rc6-fci-namespace-v2.json",
    })
    return w


def predecessor_rows(manifest):
    """Unmodified exact independently pinned FCI and schedule predecessors."""
    fci, schedule = manifest.get(previous.REVISION), manifest.get(SCHEDULE_REV)
    need(type(fci) is dict and digest_row(fci) == FCI_PIN and
         type(schedule) is dict and digest_row(schedule) == SCHEDULE_PIN, "PREDECESSORS")
    previous.validate_row(fci, expected_revision_sha256=FCI_PIN)
    need(all(fci["files_sha256"][p] == PRIOR_FIXTURES[p] for p in previous.PRIOR_FILES)
         and schedule["current_source_sha256"]["tests/test_rc6_ci_schedule_diagnostic_authority.py"]
         == PRIOR_FIXTURES["tests/test_rc6_ci_schedule_diagnostic_authority.py"], "PREVIOUS_FIXTURE")
    return fci, schedule


def validate_row(manifest, *, expected_revision_sha256, managed_stage):
    need(managed_stage is True, "STAGE")
    fci, _ = predecessor_rows(manifest)
    r = manifest.get(REVISION)
    required = {"schema","role","source_stage","provenance_mode","workflow","scope",
                "base_source_sha","base_source_tree","previous_fci_revision_sha256",
                "previous_schedule_revision_sha256","original","prior_failed_diagnostic","expected_pause_sha256",
                "prior_fixture_sha256","current_fixture_sha256","prior_plan_sha256",
                "current_plan_sha256","new_files_sha256","first_attempt_only","one_shot",
                *FALSE_FIELDS}
    need(previous._hex(expected_revision_sha256) and type(r) is dict
         and set(r) == required and digest_row(r) == expected_revision_sha256, "ROW")
    need(r["schema"] == SCHEMA and r["role"] == ROLE and r["source_stage"] == "CONFIGURED_MAIN"
         and r["provenance_mode"] == "GITHUB_MANAGED_V1" and r["workflow"] == WORKFLOW
         and r["scope"] == SCOPE and r["base_source_sha"] == BASE_SOURCE
         and r["base_source_tree"] == BASE_TREE and r["previous_fci_revision_sha256"] == FCI_PIN
         and r["previous_schedule_revision_sha256"] == SCHEDULE_PIN and r["original"] == ORIGINAL
         and r["prior_failed_diagnostic"] == PREVIOUS_FAILURE
         and all(type(r["prior_failed_diagnostic"][k]) is type(v) for k,v in PREVIOUS_FAILURE.items())
         and all(type(r["original"][k]) is type(v) for k,v in ORIGINAL.items())
         and r["expected_pause_sha256"] == fci["expected_pause_sha256"]
         and r["first_attempt_only"] is True and r["one_shot"] is True
         and all(r[k] is False for k in FALSE_FIELDS), "NARROW_ROLE")
    need(r["prior_fixture_sha256"] == PRIOR_FIXTURES and type(r["current_fixture_sha256"]) is dict
         and set(r["current_fixture_sha256"]) == set(PRIOR_FIXTURES)
         and all(previous._hex(v) and v != PRIOR_FIXTURES[p]
                 for p,v in r["current_fixture_sha256"].items())
         and r["prior_plan_sha256"] == PRIOR_PLAN_PIN
         and previous._hex(r["current_plan_sha256"]) and r["current_plan_sha256"] != PRIOR_PLAN_PIN
         and type(r["new_files_sha256"]) is dict and set(r["new_files_sha256"]) == NEW_PATHS
         and all(previous._hex(v) for v in r["new_files_sha256"].values()), "PIN_TRANSITION")
    return r


def effective_fixture_pins(old, row):
    """Explicit two-sided transition. No generic pin replacement."""
    need(type(old) is dict and bool(set(old) & set(PRIOR_FIXTURES)), "FIXTURE_SCOPE")
    paths = set(old) & set(PRIOR_FIXTURES)
    need(all(old[p] == PRIOR_FIXTURES[p] for p in paths), "FIXTURE_FROM")
    return {**old, **{p: row["current_fixture_sha256"][p] for p in paths}}


def verify_sources(root, manifest, row, *, yaml_load):
    """Check all prior FCI/schedule source, only named fixture replacements,
    and all newly reviewed source. Never rewrite old row or old workflow.
    """
    fci, schedule = predecessor_rows(manifest)
    old_fci_pins = effective_fixture_pins(fci["files_sha256"], row)
    old_schedule_pins = effective_fixture_pins(schedule["current_source_sha256"], row)
    need(all(old_fci_pins[p] == old_schedule_pins[p]
             for p in set(old_fci_pins) & set(old_schedule_pins)), "OVERLAP")
    pins = {**old_fci_pins, **old_schedule_pins, **row["new_files_sha256"],
            **row["current_fixture_sha256"], PLAN: row["current_plan_sha256"]}
    previous.verify_source(root, {"files_sha256":pins})
    for workflow, expected in ((previous.WORKFLOW, previous.expected_workflow()),
                               (WORKFLOW, expected_workflow())):
        need(digest_row(yaml_load(Path(root)/workflow)) == digest_row(expected), "WORKFLOW")
    need(FILENAME not in manifest["workflow_catalog"] and FILENAME not in manifest["operating_workflows"],
         "LEGACY_CATALOG")


def catalog_extension(root, manifest, *, expected_revision_sha256, managed_stage, yaml_load):
    path = Path(root)/WORKFLOW
    if REVISION not in manifest:
        need(not path.exists() and not path.is_symlink() and
             (not managed_stage or expected_revision_sha256 is None), "MISSING_ROW")
        return set()
    row = validate_row(manifest, expected_revision_sha256=expected_revision_sha256,
                       managed_stage=managed_stage)
    verify_sources(root,manifest,row,yaml_load=yaml_load)
    return {FILENAME}


def context(repo, phase):
    env = os.environ
    need(phase in {"admit", "observe"} and all(env.get(k)==v for k,v in ENV.items())
         and env.get("GITHUB_JOB")==phase, "CONTEXT")
    source = env.get("GITHUB_SHA")
    need(managed._sha(source) and source not in {BASE_SOURCE, admission.SOURCE}
         and env.get("GITHUB_WORKFLOW_SHA")==source, "CONTROL")
    run=previous._ids(env.get("GITHUB_RUN_ID"))
    need(run not in {admission.RUN,PREVIOUS_RUN}, "RUN")
    repository,tree=managed._checkout(repo,source)
    need(managed._git(repository,"rev-parse",BASE_SOURCE+"^{tree}").decode().strip()==BASE_TREE
         and managed._git(repository,"merge-base",BASE_SOURCE,source).decode().strip()==BASE_SOURCE,
         "PREDECESSOR_ANCESTRY")
    return repository,source,tree,run


def _identity(row, *, source, workflow_id, run_id):
    need(type(row) is dict and type(row.get("id")) is int and row["id"]==run_id
         and type(row.get("run_number")) is int and row["run_number"]==1
         and type(row.get("run_attempt")) is int and row["run_attempt"]==1
         and type(row.get("workflow_id")) is int and row["workflow_id"]==workflow_id
         and row.get("head_sha")==source and row.get("head_branch")=="main"
         and row.get("event")=="workflow_dispatch" and row.get("name")==NAME
         and previous.rest._workflow_path_exact(row.get("path"),WORKFLOW,branch="main",sha=source)
         and managed._repo(row.get("repository")) and managed._repo(row.get("head_repository"))
         and managed._owner(row.get("actor")) and managed._owner(row.get("triggering_actor"))
         and row.get("status")=="in_progress" and row.get("conclusion") is None, "LEASE_RUN")
    created,started=managed._timestamp(row["created_at"]),managed._timestamp(row["run_started_at"])
    need(created<=started,"LEASE_WINDOW")
    return {"created_at":created.isoformat(),"run_started_at":started.isoformat()}


def observe_lease(client, repository, source, tree, run_id):
    capture=managed._Capture(client)
    managed._main(capture,repository,source,tree)
    workflow_id=managed._workflow(capture,repository,source,WORKFLOW,NAME)
    prefix=f"/actions/runs/{run_id}"
    list_path=managed.PREFIX+f"/actions/workflows/{workflow_id}/runs?per_page=100"
    def listed():
        data=client.get_json(list_path)
        need(type(data) is dict and type(data.get("total_count")) is int and data["total_count"]==1
             and type(data.get("workflow_runs")) is list and len(data["workflow_runs"])==1, "LEASE_SET")
        return data["workflow_runs"][0]
    def identity(row):
        return _identity(row,source=source,workflow_id=workflow_id,run_id=run_id)
    records=[identity(capture.get(path,volatile=True)) for path in (prefix,prefix+"/attempts/1")]
    records.append(identity(listed()))
    need(records[0]==records[1]==records[2], "LEASE_IDENTITY")
    for path in (prefix,prefix+"/attempts/1"):
        need(identity(client.get_json(managed.PREFIX+path)) == records[0], "LEASE_DRIFT")
    need(identity(listed()) == records[0], "LEASE_DRIFT")
    capture.reobserve()
    return {"workflow_id":workflow_id,"run_id":run_id,"run_attempt":1,"run_number":1,
            "source_sha":source,"source_tree":tree,**records[0]}


def authenticate(*, client, control_repository, historical_repository, manifest,
                 expected_revision_sha256, phase, yaml_load):
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,managed_stage=True)
    need(not any(os.environ.get(k) or os.environ.get(v)
                 for k,v in previous.HOST_ALIASES.items()), "EARLY_CREDENTIAL")
    repo,source,tree,run=context(control_repository,phase)
    verify_sources(repo,manifest,row,yaml_load=yaml_load)
    lease=observe_lease(client,repo,source,tree,run)
    failed=authenticate_previous_failure(client,repo)
    expected=admission.authenticate(client=client,repository=historical_repository,
                                    expected_pause_sha256=row["expected_pause_sha256"])
    need(observe_lease(client,repo,source,tree,run)==lease
         and authenticate_previous_failure(client,repo)==failed, "LEASE_DRIFT")
    # No host observation proof; this is only new control lease + failed original admission.
    proof={"schema":"rc6.fci-namespace-v2-exact-one-shot-proof.v1","lease":lease,
           "prior_failed_diagnostic_sha256":digest_row(failed),
           "authority_revision_sha256":expected_revision_sha256,
           "expected_sha256":digest_row(expected),"mutation_authority":False,
           "automatic_go":False,"integral_audit_authority":False}
    return proof,expected


def authenticate_previous_failure(client, repository):
    """Exact consumed predecessor, independently reobserved, no log authority."""
    cap=managed._Capture(client)
    workflow_id=managed._workflow(cap,repository,BASE_SOURCE,previous.WORKFLOW,previous.NAME)
    need(workflow_id==PREVIOUS_WORKFLOW_ID,"PRIOR_WORKFLOW")
    prefix=f"/actions/runs/{PREVIOUS_RUN}"
    run=cap.get(prefix);attempt=cap.get(prefix+"/attempts/1")
    listing=cap.get(f"/actions/workflows/{workflow_id}/runs?per_page=100")
    need(type(listing.get("total_count")) is int and listing["total_count"]==1
         and type(listing.get("workflow_runs")) is list and len(listing["workflow_runs"])==1,"PRIOR_RUN_SET")
    for r in (run,attempt,listing["workflow_runs"][0]):
        need(type(r) is dict and type(r.get("id")) is int and r["id"]==PREVIOUS_RUN
             and type(r.get("workflow_id")) is int and r["workflow_id"]==workflow_id
             and type(r.get("run_attempt")) is int and r["run_attempt"]==1
             and type(r.get("run_number")) is int and r["run_number"]==1
             and r.get("head_sha")==BASE_SOURCE and r.get("head_branch")=="main"
             and r.get("event")=="workflow_dispatch" and r.get("name")==previous.NAME
             and previous.rest._workflow_path_exact(r.get("path"),previous.WORKFLOW,branch="main",sha=BASE_SOURCE)
             and managed._repo(r.get("repository")) and managed._repo(r.get("head_repository"))
             and managed._owner(r.get("actor")) and managed._owner(r.get("triggering_actor"))
             and r.get("status")=="completed" and r.get("conclusion")=="failure"
             and r.get("created_at")==PREVIOUS_FAILURE["run_created_at"]
             and r.get("run_started_at")==PREVIOUS_FAILURE["run_started_at"]
             and r.get("updated_at")==PREVIOUS_FAILURE["run_updated_at"],"PRIOR_RUN")
    jobs=cap.get(prefix+"/attempts/1/jobs?per_page=20")
    need(type(jobs.get("total_count")) is int and jobs["total_count"]==2
         and type(jobs.get("jobs")) is list and len(jobs["jobs"])==2,"PRIOR_JOBS")
    byid={}
    for j in jobs["jobs"]:
        need(type(j) is dict and type(j.get("id")) is int and j["id"] not in byid
             and j.get("run_id")==PREVIOUS_RUN and type(j.get("run_id")) is int
             and j.get("run_attempt")==1 and type(j.get("run_attempt")) is int
             and j.get("head_sha")==BASE_SOURCE and j.get("workflow_name")==previous.NAME
             and j.get("status")=="completed","PRIOR_JOB")
        byid[j["id"]]=j
    need(set(byid)=={PREVIOUS_ADMIT_JOB,PREVIOUS_OBSERVE_JOB},"PRIOR_JOB_SET")
    def step(j,num,name,conclusion):
        steps=j.get("steps")
        need(type(steps) is list,"PRIOR_STEPS")
        matches=[s for s in steps if type(s) is dict and s.get("number")==num]
        need(len(matches)==1 and type(matches[0]["number"]) is int
             and matches[0].get("name")==name and matches[0].get("status")=="completed"
             and matches[0].get("conclusion")==conclusion,"PRIOR_STEP")
        return matches[0]
    ad,ob=byid[PREVIOUS_ADMIT_JOB],byid[PREVIOUS_OBSERVE_JOB]
    need(ad["name"]=="Authenticate exact failed FCI physical receipt without host secrets"
         and ad["conclusion"]=="success" and ob["name"]=="Fixed namespace metadata only"
         and ob["conclusion"]=="failure","PRIOR_JOB_RESULT")
    step(ad,6,"Authenticate original and one-shot lease","success")
    step(ob,6,"Refresh original and lease","success")
    observed=step(ob,7,"Observe exact FCI namespace without mutation","failure")
    need(observed.get("started_at")==PREVIOUS_FAILURE["observe_started_at"]
         and observed.get("completed_at")==PREVIOUS_FAILURE["observe_completed_at"],"PRIOR_WINDOW")
    step(ob,8,"Preserve sanitized metadata receipt only","failure")
    artifacts=cap.get(prefix+"/artifacts?per_page=20")
    need(type(artifacts.get("total_count")) is int and artifacts["total_count"]==0
         and artifacts.get("artifacts")==[],"PRIOR_ARTIFACT")
    cap.reobserve()
    return deepcopy(PREVIOUS_FAILURE)


def verify_host_context(repository,row,expected,proof):
    _,source,tree,run=context(repository,"observe")
    need(not os.environ.get("GITHUB_TOKEN") and type(proof) is dict and
         set(proof)=={"schema","lease","prior_failed_diagnostic_sha256","authority_revision_sha256",
                      "expected_sha256","mutation_authority","automatic_go","integral_audit_authority"}
         and proof["schema"]=="rc6.fci-namespace-v2-exact-one-shot-proof.v1"
         and proof["prior_failed_diagnostic_sha256"]==digest_row(PREVIOUS_FAILURE)
         and proof["authority_revision_sha256"]==digest_row(row)
         and proof["expected_sha256"]==digest_row(expected)
         and proof["mutation_authority"] is False and proof["automatic_go"] is False
         and proof["integral_audit_authority"] is False,"PROOF")
    lease=proof["lease"]
    need(type(lease) is dict and set(lease)=={"workflow_id","run_id","run_attempt","run_number",
         "source_sha","source_tree","created_at","run_started_at"}
         and lease["source_sha"]==source and lease["source_tree"]==tree and lease["run_id"]==run
         and type(lease["run_id"]) is int and managed._id(lease["workflow_id"])
         and lease["workflow_id"]!=PREVIOUS_WORKFLOW_ID
         and type(lease["run_attempt"]) is int and lease["run_attempt"]==1
         and type(lease["run_number"]) is int and lease["run_number"]==1
         and managed._timestamp(lease["created_at"])<=managed._timestamp(lease["run_started_at"]),"LEASE")
