"""Exact prior diagnostic authentication job; observation only, never admission.

This job reads one completed, first-attempt DRAFT PR run. Its only token
bearing step runs the previously reviewed exact historical source and one independently pinned
reviewed verifier file, not candidate code,
and uses the pinned read-only verifier. Existing canonical jobs and aggregate
are unchanged. No host, mutation, dispatch, route or release authority.
"""
from scripts.rc6_ancestor_boundary_ci_constants_v3 import CHECKOUT, SETUP, UPLOAD
from scripts import rc6_ancestor_boundary_contract_v3 as actor
from scripts import rc6_ancestor_boundary_diagnostic_ci_jobs_v3 as diagnostics

JOB="ancestor-boundary-v3-prior-route-receipt"
NAME="Authenticate prior exact V3 route diagnostics (HOLD)"
SOURCE=".rc6-v3-receipt-source"
IMMUTABLE=".rc6-v3-receipt-immutable"
REVIEWED=".rc6-v3-receipt-reviewed"
REVIEWED_SHA="1ca0ae8a455fa8938b80c01925ec9571579da05f"
REVIEWED_TREE="2d5f0ee9f4af5cd180ef2b785b48f87aa86a0ab8"
REVIEWED_MODULE="scripts/rc6_ancestor_boundary_diagnostic_receipt_v3.py"
REVIEWED_MODULE_SHA256="1b853a2eca01adfd6e8dd2afa617bef116140a4f2e135cd55a0ecd4f8ecee015"
PRIOR_BASE_SHA="22937d5d15ad3b5c02784cc2e286f34785234cf1"
PRIOR_PULL_ID=6162143013
FILE="rc6-v3-prior-route-receipt.json"
TOKEN="RC6_PRIOR_DIAGNOSTIC_TOKEN"
PRIOR={
    "repository":"mbalbo2023/Porota-trading","repository_id":1338680554,
    "workflow":".github/workflows/ci.yml","candidate_sha":"c5d37e95ca89a77c6171a21d4e50ea40492c9647",
    "candidate_tree":"bd48333d2618fd89fe9316ec39a5503ac6bbf6f8",
    "workflow_sha":"fbccf04212b2ec89a21c0956197b1a412fdc8150",
    "event":"pull_request","head_branch":"rc6/323-integracion-unica-fix-forward-20261231",
    "pull_number":1499,"run_id":52982247380,"run_attempt":1,
}
PRIOR_WORKFLOW_ID=339026861
PRIOR_ARTIFACTS={
    "product":{"job_id":164044125165,"artifact_id":18337406244,"size":176761,
        "archive_sha256":"27e255b5677e659c05bec03f255d3aecc47b605a0c2c9accaff67bc63bd513ac",
        "member_sha256":"1a41c776d5b57ca5f32d3f03dbddaea9436adf87e79383438ff5506579d5d655"},
    "control":{"job_id":164044125233,"artifact_id":18335859433,"size":132038,
        "archive_sha256":"e2ac7f772130fa7294d250e82a6bc9e3055c6ae211cc84d869ec6a62ecc720d9",
        "member_sha256":"367c20098fba4c2798439c183167014ea09e37e19cf0606aa60c6ddb409ffba9"},
    "selector":{"job_id":164044125174,"artifact_id":18336843553,"size":14561,
        "archive_sha256":"03ae62a20e67eeef1080c11f4914c6d37c74ddba997e094151bbb7ba305ed1f5",
        "member_sha256":"db18ed94386ab133581f9dbe1b63deb48438073fc1a0878905469a62c00acc95"},
}

# Inline program is workflow source, but executes only inside fixed HEAD106.
# It cannot import successor candidate code with the token.
PROGRAM = (
    "PRIOR="+repr(PRIOR)+"\nARTIFACTS="+repr(PRIOR_ARTIFACTS)+
    "\nWORKFLOW_ID="+repr(PRIOR_WORKFLOW_ID)+"\nIMMUTABLE="+repr(IMMUTABLE)+
    "\nSOURCE="+repr(SOURCE)+"\nFILE="+repr(FILE)+"\nTOKEN="+repr(TOKEN)+"\nJOB="+repr(JOB)+
    "\nREVIEWED="+repr(REVIEWED)+"\nREVIEWED_SHA="+repr(REVIEWED_SHA)+"\nREVIEWED_TREE="+repr(REVIEWED_TREE)+
    "\nREVIEWED_MODULE="+repr(REVIEWED_MODULE)+"\nREVIEWED_MODULE_SHA256="+repr(REVIEWED_MODULE_SHA256)+
    "\nPRIOR_BASE_SHA="+repr(PRIOR_BASE_SHA)+"\nPRIOR_PULL_ID="+repr(PRIOR_PULL_ID)+"\n"+
    r'''
import hashlib,json,os,sys,stat,types
from pathlib import Path
_INITIAL_TOKEN=os.environ.pop(TOKEN,"") if __name__=="__main__" else ""
from scripts import rc6_ancestor_boundary_ci_selector_v3 as selector
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as catalog
from scripts import rc6_ancestor_boundary_diagnostic_receipt_v3 as diagnostic
from scripts import rc6_ancestor_boundary_ci_witness_receipt_v3 as witness
from scripts import rc6_workflow_authority_guard as guard
from scripts import rc6_r163_trusted_postrun_byte_audit as rest
from scripts import rc6_ancestor_boundary_contract_v3 as actor

def need(ok):
    if not ok:raise ValueError("PRIOR_RECEIPT_UNVERIFIED")

class ReviewedHold(ValueError):
    REASONS=frozenset({"CHECKOUT_IDENTITY","SOURCE_READ","SOURCE_DIGEST","RAW_DIGEST",
                       "NAMESPACE","MODULE_EXEC","MODULE_ORIGIN","MODULE_CONTRACT"})
    def __init__(self,reason):
        self.reason=reason if reason in self.REASONS else "UNEXPECTED"
        super().__init__("PRIOR_REVIEWED_UNVERIFIED")

def reviewed_check(reason,action):
    try:
        return action()
    except Exception:
        raise ReviewedHold(reason) from None

def reviewed_bytes(root):
    reviewed_check("CHECKOUT_IDENTITY",lambda:need(selector.checkout_identity(root)==(REVIEWED_SHA,REVIEWED_TREE)))
    raw=reviewed_check("SOURCE_READ",lambda:catalog._source_bytes(root,REVIEWED_MODULE,frozenset({REVIEWED_MODULE})))
    reviewed_check("SOURCE_DIGEST",lambda:need(hashlib.sha256(raw).hexdigest()==REVIEWED_MODULE_SHA256))
    return raw

def reviewed_module(raw,current):
    reviewed_check("RAW_DIGEST",lambda:need(type(raw) is bytes and hashlib.sha256(raw).hexdigest()==REVIEWED_MODULE_SHA256))
    # Duplicate occurrences of the same canonical historical directory do
    # not add an import source; any foreign or empty namespace still blocks.
    root=current/"scripts"
    import scripts
    reviewed_check("NAMESPACE",lambda:need({Path(x).resolve(strict=True) for x in scripts.__path__}=={root}))
    module=types.ModuleType("_rc6_reviewed_prior_receipt")
    module.__file__=REVIEWED_MODULE
    reviewed_check("MODULE_EXEC",lambda:exec(compile(raw,REVIEWED_MODULE,"exec"),module.__dict__))
    reviewed_check("MODULE_ORIGIN",lambda:need(module.selector is selector and module.catalog is catalog and module.transport is witness and module.rest is rest
         and all(Path(x.__file__).resolve(strict=True).is_relative_to(root) for x in
                 (module.selector,module.catalog,module.transport,module.rest,module.quorum,module.routes,module.producer,module.jobs_contract))))
    reviewed_check("MODULE_CONTRACT",lambda:need(module.PRIOR_BASE_SHA==PRIOR_BASE_SHA and module.PRIOR_PULL_ID==PRIOR_PULL_ID
         and module.FALSE==diagnostic.FALSE))
    return module

def event_bytes():
    runner=selector._exact_dir(os.environ["RUNNER_TEMP"])
    relative="_github_workflow/event.json"
    need(Path(os.environ["GITHUB_EVENT_PATH"])==runner/relative)
    # Runner-owned descriptor-safe input, not a file in any source checkout.
    target=runner/relative
    st=target.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid() and st.st_nlink==1
         and stat.S_IMODE(st.st_mode)&0o022==0)
    raw=catalog._source_bytes(runner,relative,frozenset({relative}))
    # Tie the independently checked owner/mode to the bounded descriptor
    # read across this observation. This is not a continuous filesystem fence;
    # only the trusted hosted runner executes here, no candidate code.
    need(catalog._stamp(st)==catalog._stamp(target.lstat()))
    return raw

def verify_role_pins(result,event_pair):
    need(type(event_pair) is tuple and len(event_pair)==2 and all(selector.sha(v) for v in event_pair))
    binding=result.get("prior_pull_binding")
    need(type(binding) is dict and set(binding)=={"kind","pull_id","pull_number","historical_base_sha","event_head_sha","event_base_sha"}
         and binding["kind"] in ("HISTORICAL_PAIR","RUNNER_EVENT_PAIR")
         and witness.fields(binding,{"pull_id":PRIOR_PULL_ID,"pull_number":PRIOR["pull_number"],"historical_base_sha":PRIOR_BASE_SHA,
                                     "event_head_sha":event_pair[0],"event_base_sha":event_pair[1]}))
    need(result["state"]=="OFFICIAL_DIAGNOSTIC_EVIDENCE_MATCH_ONLY"
         and result["remote_authentication"]=="PINNED_GITHUB_READONLY_REST_TRANSPORT"
         and result["run_conclusion"]=="failure" and result["run_id"]==PRIOR["run_id"]
         and result["run_attempt"]==1 and result["candidate_sha"]==PRIOR["candidate_sha"]
         and result["candidate_tree"]==PRIOR["candidate_tree"] and result["workflow_sha"]==PRIOR["workflow_sha"]
         and all(result[k] is False for k in diagnostic.FALSE)
         and set(result["roles"])=={"product","control"})
    for role,observed in result["roles"].items():
        pinned=ARTIFACTS[role]
        need(all(observed[k]==pinned[k] for k in ("job_id","artifact_id","archive_sha256","member_sha256"))
             and all(observed[k] is False for k in diagnostic.FALSE)
             and observed["same_full_node_set"] and not observed["current_missing_declarations"]
             and not observed["immutable_missing_declarations"] and not observed["immutable_failed_or_skipped"])
    return result

def selector_observation(client,manifest,verification,sources):
    # The ordinary selector admission verifier requires a green aggregate.
    # For a RED prior run, inspect its already-green selector only as
    # observation; never call the release/selector admission path.
    root="/actions/runs/"+str(PRIOR["run_id"]);attempt=root+"/attempts/1"
    records={}
    def observe(path):
        v=witness.record(client,path);records[path]=v;return v
    workflow=observe("/actions/workflows/ci.yml")
    need(witness.fields(workflow,{"id":WORKFLOW_ID,"state":"active","path":selector.WORKFLOW,"name":witness.WORKFLOW_NAME}))
    run,first=observe(root),observe(attempt)
    conclusion,run_window=diagnostic.verify_run(run,PRIOR,WORKFLOW_ID)
    first_conclusion,window=diagnostic.verify_run(first,PRIOR,WORKFLOW_ID)
    need(conclusion==first_conclusion=="failure" and run_window[0]<=window[0]<window[1]<=run_window[1])
    jobs=witness.listing(observe(attempt+"/jobs?per_page=100"),"jobs")
    expected_name=selector.workflow_job()["name"]
    selected=[j for j in jobs if j.get("name")==expected_name]
    need(len(selected)==1);job=selected[0]
    status,job_window=diagnostic.verify_job(job,PRIOR,window,diagnostic=True)
    fixed=ARTIFACTS["selector"];need(job["id"]==fixed["job_id"])
    steps=job.get("steps");wanted=[s["name"] for s in selector.workflow_job()["steps"]]
    need(type(steps) is list and len(steps)<=64 and all(type(s) is dict for s in steps))
    matched=[s for s in steps if s.get("name") in wanted]
    need([s["name"] for s in matched]==wanted and all(witness.fields(s,{"status":"completed","conclusion":"success"}) for s in matched))
    upload=matched[-1];last=job_window[0]
    for step in matched:
        start,finish=witness.timestamp(step["started_at"]),witness.timestamp(step["completed_at"])
        need(last<=start<=finish<=job_window[1]);last=finish
    listing=observe(root+"/artifacts?per_page=100")
    rows=witness.listing(listing,"artifacts")
    need({r["id"] for r in rows}=={p["artifact_id"] for p in ARTIFACTS.values()})
    for fixed_role in ARTIFACTS.values():
        row=[r for r in rows if r["id"]==fixed_role["artifact_id"]][0]
        need(row["size_in_bytes"]==fixed_role["size"] and row["digest"]=="sha256:"+fixed_role["archive_sha256"])
    name="rc6-ancestor-boundary-v3-ci-witness-"+str(PRIOR["run_id"])+"-1"
    listed=rest._select_attempt_artifact(listing,name)
    need(listed["id"]==fixed["artifact_id"])
    detail=observe("/actions/artifacts/"+str(listed["id"]))
    aid,digest,size=rest._artifact_identity(listing,detail,name=name,sha=PRIOR["candidate_sha"],run_id=PRIOR["run_id"],attempt_window=window)
    need((aid,digest,size)==(fixed["artifact_id"],fixed["archive_sha256"],fixed["size"])
         and witness.fields(detail.get("workflow_run"),{"repository_id":PRIOR["repository_id"],"head_repository_id":PRIOR["repository_id"]}))
    created,updated=witness.timestamp(detail["created_at"]),witness.timestamp(detail["updated_at"])
    need(job_window[0]<created<=updated<=job_window[1]
         and witness.timestamp(upload["started_at"])<=created<=updated<=witness.timestamp(upload["completed_at"]))
    data=client.get_zip(aid);need(len(data)==size and hashlib.sha256(data).hexdigest()==digest)
    payload,value=witness.artifact_member(data)
    need(hashlib.sha256(payload).hexdigest()==fixed["member_sha256"])
    observed=selector.verify_witness(value,expected={**PRIOR,"job":selector.JOB},manifest=manifest,verification=verification,sources=sources)
    need(all(observed[k] is False for k in selector.FALSE_FIELDS))
    for path,before in records.items():need(witness.record(client,path)==before)
    return {**observed,"artifact_id":aid,"job_id":job["id"],"archive_sha256":digest,"member_sha256":fixed["member_sha256"],
            "historical_count":value["historical"]["executed"],"current_count":value["current"]["executed"],
            "state":"OFFICIAL_PRIOR_SELECTOR_OBSERVATION_ONLY"}

def main():
    global _INITIAL_TOKEN
    stage="CONTEXT"
    try:
        token=_INITIAL_TOKEN or os.environ.pop(TOKEN,"")
        _INITIAL_TOKEN=""
        need(token and not any(os.environ.get(k) for k in selector.HOST_ALIASES+("GH_TOKEN","GITHUB_TOKEN"))
             and os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
             and os.environ.get("GITHUB_REPOSITORY")==PRIOR["repository"] and os.environ.get("GITHUB_EVENT_NAME")=="pull_request"
             and os.environ.get("GITHUB_REPOSITORY_ID")==str(PRIOR["repository_id"])
             and os.environ.get("GITHUB_JOB")==JOB and os.environ.get("GITHUB_HEAD_REF")==PRIOR["head_branch"]
             and os.environ.get("GITHUB_BASE_REF")=="main" and os.environ.get("GITHUB_REF")=="refs/pull/1499/merge"
             and os.environ.get("GITHUB_RUN_ATTEMPT")=="1" and os.environ.get("GITHUB_RUN_ID","").isascii()
             and os.environ.get("GITHUB_RUN_ID","").isdigit() and int(os.environ["GITHUB_RUN_ID"])>0
             and int(os.environ["GITHUB_RUN_ID"])!=PRIOR["run_id"])
        stage="EXACT_CHECKOUTS"
        workspace=selector._exact_dir(os.environ["GITHUB_WORKSPACE"])
        current=selector._exact_dir(Path.cwd());old=selector._exact_dir(workspace/IMMUTABLE)
        reviewed=selector._exact_dir(workspace/REVIEWED)
        need(current==workspace/SOURCE and len({current,old,reviewed})==3
             and selector.checkout_identity(current)==(PRIOR["candidate_sha"],PRIOR["candidate_tree"])
             and selector.checkout_identity(old)==(actor.BASE_SOURCE,actor.BASE_TREE)
             and selector.checkout_identity(reviewed)==(REVIEWED_SHA,REVIEWED_TREE))
        stage="SOURCE_CUSTODY"
        manifest=json.loads((current/"ops/policy/retired-workflows.json").read_bytes())
        verification=guard._ancestor_boundary_v3_validation(managed=True)
        receipt=guard.verify(current);need(receipt.get("ancestor_boundary_v3_source_custody") is True
            and receipt.get("automatic_go") is False and receipt.get("release_admission") is False)
        _,_,_,previous=catalog.validate_row(manifest,**verification)
        pins=catalog.legacy_fixture_pins(previous)
        sources={"current":selector.read_partition_sources(current,pins),"immutable":selector.read_partition_sources(old,pins)}
        need(sources["current"]==sources["immutable"])
        policy={"scope_raw":(current/".github/control-ci-scopes.json").read_bytes(),
            "plan_raw":(current/"ops/policy/rc6-dual-suite-plan-v1.json").read_bytes(),
            "sdk_raw":(current/"ops/policy/sdk-archive-tests.json").read_bytes()}
        workflow_raw=(current/selector.WORKFLOW).read_bytes()
        stage="REVIEWED_VERIFIER_PIN"
        raw=reviewed_bytes(reviewed);verified=reviewed_module(raw,current)
        stage="RUNNER_EVENT_CUSTODY"
        event_raw=event_bytes();event=rest.load_unique_json(event_raw)
        event_pair=verified.live_pull_pair(event,PRIOR)
        stage="PRIOR_DIAGNOSTIC_REST"
        result=verify_role_pins(verified.verify_official_readonly(token,expected=PRIOR,manifest=manifest,
            verification=verification,sources=sources,policy=policy,workflow_raw=workflow_raw,prior_live_event=event),event_pair)
        stage="PRIOR_SELECTOR_REST"
        partition=selector.exact_partition_pins(manifest,verification=verification)
        selector_sources={"current":selector.read_partition_sources(current,partition["current"]),
                          "historical":selector.read_partition_sources(old,partition["historical"])}
        client=rest.GitHubReadOnlyREST(token)
        selection=selector_observation(client,manifest,verification,selector_sources)
        del token,client
        stage="FINAL_CUSTODY"
        need(selector.checkout_identity(current)==(PRIOR["candidate_sha"],PRIOR["candidate_tree"])
             and selector.checkout_identity(old)==(actor.BASE_SOURCE,actor.BASE_TREE)
             and reviewed_bytes(reviewed)==raw and event_bytes()==event_raw
             and guard.verify(current)==receipt)
        verdict={"schema":"rc6.v3-prior-official-receipt-observation.v1",
            "state":"OFFICIAL_PRIOR_DIAGNOSTICS_OBSERVATION_ONLY","prior":PRIOR,
            "observation_run_id":int(os.environ["GITHUB_RUN_ID"]),"observation_attempt":1,
            "reviewed_verifier":{"source":REVIEWED_SHA,"tree":REVIEWED_TREE,"module_sha256":REVIEWED_MODULE_SHA256},
            "diagnostics":result,"selector":selection,"runtime":"NO_VERIFICADO",**diagnostic.FALSE}
        output=selector.canonical(verdict)+b"\n";need(0<len(output)<=2*1024*1024)
        target=selector._exact_dir(os.environ["RUNNER_TEMP"])/FILE
        fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_CLOEXEC|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,"wb") as stream:stream.write(output)
        need(stat.S_IMODE(target.stat().st_mode)==0o600)
        print("V3_PRIOR_OFFICIAL_RECEIPT=OBSERVATION_ONLY|automatic_go=NO|runtime=NO_VERIFICADO")
    except ReviewedHold as exc:
        print("V3_PRIOR_OFFICIAL_RECEIPT=HOLD|stage="+stage+"|reason="+exc.reason,file=sys.stderr)
        return 2
    except Exception:
        print("V3_PRIOR_OFFICIAL_RECEIPT=HOLD|stage="+stage,file=sys.stderr)
        return 2
    return 0

if __name__=="__main__":raise SystemExit(main())
''')

def job():
    e=lambda x:"${{ "+x+" }}"
    checkout=lambda path,ref:{"name":"Checkout exact "+path,"uses":CHECKOUT,"timeout-minutes":5,
        "with":{"ref":ref,"path":path,"fetch-depth":1,"persist-credentials":False}}
    return {"name":NAME,"needs":"infrastructure","if":diagnostics.PULL_ONLY_IF,
        "runs-on":"ubuntu-24.04","timeout-minutes":20,
        "permissions":{"contents":"read","actions":"read"},"env":{"PYTHONDONTWRITEBYTECODE":"1"},
        "steps":[checkout(SOURCE,PRIOR["candidate_sha"]),checkout(IMMUTABLE,actor.BASE_SOURCE),checkout(REVIEWED,REVIEWED_SHA),
            {"name":"Select reviewed Python","uses":SETUP,"timeout-minutes":3,"with":{"python-version":"3.12.16"}},
            {"name":"Install exact prior control lock","shell":"bash","working-directory":SOURCE,"timeout-minutes":4,
             "run":"set -Eeuo pipefail\npython3 -B -m scripts.rc6_main_ci_scope validate-control-deps\npython3 -m pip install --disable-pip-version-check -r .github/requirements-control-ci.txt\n"},
            {"name":"Authenticate prior immutable run and diagnostic artifacts (HOLD)","shell":"bash",
             "working-directory":SOURCE,"timeout-minutes":10,"env":{TOKEN:e("github.token")},
             "run":"set -Eeuo pipefail\numask 077\npython3 -B - <<'RC6_PRIOR_RECEIPT_PY'\n"+PROGRAM+"\nRC6_PRIOR_RECEIPT_PY\n"},
            {"name":"Preserve prior authenticated diagnostic observation (HOLD)","uses":UPLOAD,"timeout-minutes":3,
             "with":{"name":"rc6-v3-prior-official-receipt-"+e("github.run_id")+"-"+e("github.run_attempt"),
                     "path":e("runner.temp")+"/"+FILE,"if-no-files-found":"error","retention-days":7,"overwrite":False}}]}
