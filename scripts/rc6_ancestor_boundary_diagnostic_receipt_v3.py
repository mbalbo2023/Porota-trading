"""Read-only V3 route diagnostic receipt. RED accepted solely as observation.

Historical run SHA and merge parents are immutable. Nested PR details in
GitHub run REST are a mutable live projection. RED is observation only.

Not the CI selector witness/admission verifier. No actor lease, host access,
release authority or test delegation is possible from this module. Raw pytest
parameter values/tracebacks are neither retained nor fetched.
"""
from __future__ import annotations
import base64,hashlib,io,stat,zipfile
from scripts import rc6_ancestor_boundary_ci_selector_v3 as selector
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as catalog
from scripts import rc6_ancestor_boundary_declaration_quorum_v3 as quorum
from scripts import rc6_ancestor_boundary_node_routes_v3 as routes
from scripts import rc6_ancestor_boundary_route_diagnostic_v3 as producer
from scripts import rc6_ancestor_boundary_diagnostic_ci_jobs_v3 as jobs_contract
from scripts import rc6_ancestor_boundary_ci_witness_receipt_v3 as transport
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

MAX_ZIP=2*1024*1024
MAX_MEMBER=MAX_ZIP+1
ROLES={"product":(jobs_contract.PRODUCT,jobs_contract.PRODUCT_FILE),
       "control":(jobs_contract.CONTROL,jobs_contract.CONTROL_FILE)}
FALSE={**dict.fromkeys(selector.FALSE_FIELDS,False),**routes.FALSE,
       "mutation_authority":False,"dispatch_authority":False,"root_authority":False}
# Independently reviewed immutable coordinates and stable PR identity. Only
# explicit prior-observation mode uses these coordinates.
PRIOR_EXACT = {
    "candidate_sha": "c5d37e95ca89a77c6171a21d4e50ea40492c9647",
    "candidate_tree": "bd48333d2618fd89fe9316ec39a5503ac6bbf6f8",
    "workflow_sha": "fbccf04212b2ec89a21c0956197b1a412fdc8150",
    "run_id": 52982247380, "run_attempt": 1,
}
PRIOR_BASE_SHA = "22937d5d15ad3b5c02784cc2e286f34785234cf1"
PRIOR_PULL_ID = 6162143013
PRIOR_WORKFLOW_ID = 339026861
PRIOR_PULL_URL = "https://api.github.com/repos/mbalbo2023/Porota-trading/pulls/1499"
PRIOR_REPO_URL = "https://api.github.com/repos/mbalbo2023/Porota-trading"


def pull_pair(row, expected):
    """Validate exact PR identity; its branch SHA pair is not historical proof."""
    need(fields(row, {"id": PRIOR_PULL_ID, "number": expected["pull_number"],
                      "url": PRIOR_PULL_URL}), "PULL_IDENTITY")
    pair = []
    for side, ref in (("head", expected["head_branch"]), ("base", "main")):
        branch = row.get(side)
        need(fields(branch, {"ref": ref}) and selector.sha(branch.get("sha"))
             and fields(branch.get("repo"), {"id": expected["repository_id"],
                        "url": PRIOR_REPO_URL, "name": "Porota-trading"}), "PULL_BRANCH_REPO")
        pair.append(branch["sha"])
    return tuple(pair)


def live_pull_pair(event, expected):
    """Validate the independently obtained current runner pull_request event.

    The caller MUST establish runner event-file custody without executing
    current candidate code. This pure verifier never confers token authority
    on caller-supplied fixtures.
    """
    expected_identity(expected)
    need(fields(expected, PRIOR_EXACT), "EXACT_PRIOR_ONLY")
    need(fields(event, {"number": expected["pull_number"]})
         and transport.repo(event.get("repository")), "LIVE_PULL_CONTEXT")
    row = event.get("pull_request")
    need(fields(row, {"draft": True, "state": "open"}), "LIVE_DRAFT_PULL")
    pair = pull_pair(row, expected)
    for side in ("head", "base"):
        need(transport.repo(row[side]["repo"]), "LIVE_PULL_REPO")
    return pair


def verify_prior_pull(run, attempt, merge, expected, live_event):
    """Bind immutable history and stable nested PR metadata independently."""
    expected_identity(expected)
    live_pair = live_pull_pair(live_event, expected)
    historical = (expected["candidate_sha"], PRIOR_BASE_SHA)
    def snapshot(row):
        pulls = row.get("pull_requests")
        need(type(pulls) is list and len(pulls) == 1, "PULL_CARDINALITY")
        pair = pull_pair(pulls[0], expected)
        need(pair in (historical, live_pair), "PULL_SNAPSHOT_PAIR")
        return pulls[0]
    nested = snapshot(run)
    need(nested == snapshot(attempt), "PULL_SNAPSHOT")
    parents = merge.get("parents")
    need(fields(merge, {"sha": expected["workflow_sha"]}) and type(parents) is list
         and len(parents) == 2 and fields(parents[0], {"sha": PRIOR_BASE_SHA})
         and fields(parents[1], {"sha": expected["candidate_sha"]})
         and fields(merge.get("tree"), {"sha": expected["candidate_tree"]}), "PULL_MERGE")
    observed_pair = pull_pair(nested, expected)
    return {"kind": "HISTORICAL_PAIR" if observed_pair == historical else "RUNNER_EVENT_PAIR",
            "pull_id": PRIOR_PULL_ID, "pull_number": expected["pull_number"],
            "historical_base_sha": PRIOR_BASE_SHA,
            "event_head_sha": live_pair[0], "event_base_sha": live_pair[1]}

PHASES={"setup","call","teardown"}
OUTCOMES={"passed","failed","skipped"}

class Hold(ValueError):pass

def need(ok,reason):
    if not ok:raise Hold("V3_DIAGNOSTIC_RECEIPT_"+reason)


def exact_fields(value,keys):return type(value) is dict and set(value)==set(keys)
def sha(v):return catalog.hex_digest(v)
def fields(row,wanted):return transport.fields(row,wanted)


def expected_identity(expected):
    need(exact_fields(expected,{"repository","repository_id","workflow","candidate_sha","candidate_tree",
        "workflow_sha","event","head_branch","pull_number","run_id","run_attempt"}),"IDENTITY_SHAPE")
    selector.validate_identity({**expected,"job":selector.JOB})
    need(expected["event"]=="pull_request" and expected["head_branch"]==jobs_contract.PULL_BRANCH
         and expected["pull_number"]==jobs_contract.PULL_NUMBER and expected["run_attempt"]==1,"DRAFT_PR_SCOPE")


def node_rows(value,declared,*,empty=False):
    need(type(value) is list and (empty or bool(value)) and len(value)<=quorum.MAX_NODES,"NODE_LIST")
    out={}
    for row in value:
        need(exact_fields(row,{"base","node_sha256"}) and type(row["base"]) is str and row["base"] in declared
             and sha(row["node_sha256"]) and row["node_sha256"] not in out,"NODE_IDENTITY")
        out[row["node_sha256"]]=row["base"]
    need(value==ordered_nodes(out),"NODE_ORDER")
    return out


def ordered_nodes(mapping):
    return sorted(({"base":base,"node_sha256":key} for key,base in mapping.items()),key=lambda r:(r["base"],r["node_sha256"]))


def phase_row(row,nodes):
    need(exact_fields(row,{"base","node_sha256","phase","outcome","xfail"})
         and type(row["node_sha256"]) is str and row["node_sha256"] in nodes
         and row["base"]==nodes[row["node_sha256"]] and type(row["phase"]) is str and row["phase"] in PHASES
         and type(row["outcome"]) is str and row["outcome"] in OUTCOMES and type(row["xfail"]) is bool,"PHASE_ROW")
    return (row["node_sha256"],row["phase"]),(row["outcome"],row["xfail"])


def verify_execution(report,declared):
    fields_set={"selected","collection_sha256","phase_sha256","node_fingerprints","node_fingerprints_sha256",
        "phase_fingerprints","phase_fingerprints_sha256","additional_log_fingerprints","process_exit_code",
        "failed_or_skipped","state"}|set(routes.FALSE)
    need(exact_fields(report,fields_set) and all(report[k] is False for k in routes.FALSE),"EXECUTION_SHAPE")
    nodes=node_rows(report["node_fingerprints"],declared)
    need(type(report["selected"]) is int and report["selected"]==len(nodes)
         and all(sha(report[k]) for k in ("collection_sha256","phase_sha256"))
         and report["node_fingerprints_sha256"]==quorum.digest(report["node_fingerprints"]),"EXECUTION_NODE_DIGEST")
    phases=report["phase_fingerprints"]
    need(type(phases) is list and 0<len(phases)<=3*len(nodes) and report["phase_fingerprints_sha256"]==quorum.digest(phases),"PHASE_DIGEST")
    seen={};failures=[]
    for row in phases:
        key,outcome=phase_row(row,nodes);need(key not in seen,"PHASE_DUPLICATE");seen[key]=outcome
        if outcome[0]!="passed" or outcome[1]:failures.append(row)
    for key in nodes:
        setup,call,teardown=(seen.get((key,p)) for p in ("setup","call","teardown"))
        need(setup is not None and teardown is not None and (call is not None or setup[0]!="passed"),"PHASE_MISSING")
    logs=report["additional_log_fingerprints"]
    need(type(logs) is list and len(logs)<=10*len(nodes),"LOG_BOUND")
    for row in logs:
        key,outcome=phase_row(row,nodes)
        need(outcome[0]!="passed" or outcome[1],"LOG_UNEXPECTED_PASS")
        if outcome!=seen.get(key):failures.append({**row,"additional_log":True})
    hard=any(r["outcome"]=="failed" and not r["xfail"] for r in failures)
    code=report["process_exit_code"]
    need(type(code) is int and code in (0,1) and (code==0 or bool(failures)) and not (hard and code==0),"PROCESS_EXIT")
    need(selector.canonical(report["failed_or_skipped"])==selector.canonical(failures)
         and report["state"]==("OBSERVED_RED" if failures else "OBSERVED_ALL_PHASES_PASS"),"FAILURE_SUMMARY")
    return nodes,failures


def verify_role(value,*,role,expected,declared):
    job,_=ROLES[role]
    keys={"schema","profile","profile_contract","state","declared_count","current_missing_declarations","immutable_missing_declarations",
        "same_full_node_set","current_only","immutable_only","current","immutable","candidate_sha","candidate_tree","immutable_sha","immutable_tree",
        "run_id","run_attempt","workflow_sha","event","job","source_has_v3_custody","profile_pins_sha256","parent_collection"}|set(routes.FALSE)
    need(exact_fields(value,keys) and fields(value,{"schema":"rc6.v3-route-diagnostic.v2","profile":role,"profile_contract":routes.ROUTES[role],
        "state":"SOURCE_ONLY_DIAGNOSTIC_HOLD","declared_count":len(declared),"candidate_sha":expected["candidate_sha"],"candidate_tree":expected["candidate_tree"],
        "immutable_sha":producer.actor.BASE_SOURCE,"immutable_tree":producer.actor.BASE_TREE,"run_id":expected["run_id"],"run_attempt":expected["run_attempt"],
        "workflow_sha":expected["workflow_sha"],"event":expected["event"],"job":job,"source_has_v3_custody":True,
        "profile_pins_sha256":producer.profile_pins_digest()}) and all(value[k] is False for k in routes.FALSE),"ROLE_BINDING")
    current,current_failed=verify_execution(value["current"],declared);old,old_failed=verify_execution(value["immutable"],declared)
    need(all(current[k]==old[k] for k in current.keys()&old.keys()),"NODE_HASH_ALIAS")
    left={k:current[k] for k in current.keys()-old.keys()};right={k:old[k] for k in old.keys()-current.keys()}
    need(type(value["same_full_node_set"]) is bool and value["same_full_node_set"]==(current==old)
         and node_rows(value["current_only"],declared,empty=True)==left and node_rows(value["immutable_only"],declared,empty=True)==right
         and value["current_missing_declarations"]==sorted(set(declared)-set(current.values()))
         and value["immutable_missing_declarations"]==sorted(set(declared)-set(old.values())),"ROLE_COMPARISON")
    parent=value["parent_collection"];need(exact_fields(parent,{"current","immutable"}),"PARENT_SHAPE")
    for label,nodes in (("current",current),("immutable",old)):
        p=parent[label];need(exact_fields(p,{"selected_count","selected_sha256","legacy_declarations_observed"})
            and type(p["selected_count"]) is int and len(nodes)<=p["selected_count"]<=routes.MAX_NODES and sha(p["selected_sha256"])
            and type(p["legacy_declarations_observed"]) is int and p["legacy_declarations_observed"]==len(set(nodes.values())),"PARENT_BINDING")
    return {"profile":role,"current_nodes":len(current),"immutable_nodes":len(old),"same_full_node_set":current==old,
            "current_missing_declarations":value["current_missing_declarations"],"immutable_missing_declarations":value["immutable_missing_declarations"],
            "current_only":ordered_nodes(left),"immutable_only":ordered_nodes(right),"current_failed_or_skipped":current_failed,"immutable_failed_or_skipped":old_failed,
            "parent_collection":parent,"parent_collection_full_digest_rederivation":"NO_VERIFICADO",
            "raw_collection_and_phase_digest_rederivation":"NO_VERIFICADO_HASH_ONLY_FINGERPRINTS_VERIFIED",**FALSE}


def independent_declarations(manifest,verification,sources,policy):
    _,_,_,prior=catalog.validate_row(manifest,**verification)
    pins=catalog.legacy_fixture_pins(prior);need(exact_fields(sources,{"current","immutable"})
        and type(sources["current"]) is dict and sources["current"]==sources["immutable"] and set(sources["current"])==set(pins),"LEGACY_SOURCES")
    quorum.declaration_inventory(sources["current"],pins)
    fixed=routes.fixed_routes(**policy)
    return {r:quorum.declaration_inventory({p:sources["immutable"][p] for p in fixed[r]},{p:pins[p] for p in fixed[r]})[0] for r in ROLES}


def verify_run(row,expected,workflow_id):
    # The only deliberate difference from authority receipt: failure is a
    # valid observed run conclusion. It is never reinterpreted as success.
    conclusion=row.get("conclusion")
    need(conclusion in ("success","failure"),"RUN_CONCLUSION")
    need(fields(row,{"id":expected["run_id"],"workflow_id":workflow_id,"run_attempt":expected["run_attempt"],"name":transport.WORKFLOW_NAME,
        "head_sha":expected["candidate_sha"],"head_branch":expected["head_branch"],"event":expected["event"],"status":"completed","conclusion":conclusion})
        and transport.repo(row.get("repository")) and transport.repo(row.get("head_repository")),"RUN_IDENTITY")
    p=selector.WORKFLOW;b=expected["head_branch"]
    variants={p,p+"@"+b,p+"@refs/heads/"+b,p+"@"+expected["candidate_sha"],p+"@"+expected["workflow_sha"]}
    if expected["event"]=="pull_request":variants.add(p+f'@refs/pull/{expected["pull_number"]}/merge')
    need(type(row.get("path")) is str and row["path"] in variants,"WORKFLOW_PATH")
    start,end=transport.timestamp(row.get("run_started_at")),transport.timestamp(row.get("updated_at"));need(start<end,"RUN_WINDOW")
    return conclusion,(start,end)


def verify_job(job,expected,window,*,diagnostic=False):
    conclusion=job.get("conclusion")
    need(conclusion in (("success",) if diagnostic else ("success","failure")) and fields(job,{"run_id":expected["run_id"],"run_attempt":expected["run_attempt"],
        "head_sha":expected["candidate_sha"],"status":"completed","conclusion":conclusion}),"JOB_IDENTITY")
    start,end=transport.timestamp(job.get("started_at")),transport.timestamp(job.get("completed_at"))
    need(window[0]<=start<end<=window[1],"JOB_WINDOW");return conclusion,(start,end)


def verify_role_steps(job,expected_job,window):
    steps=job.get("steps");wanted=[x["name"] for x in expected_job["steps"]]
    wrappers={"Set up job","Complete job"}|{"Post "+x["name"] for x in expected_job["steps"] if "uses" in x}
    need(type(steps) is list and 0<len(steps)<=64 and all(type(x) is dict and type(x.get("name")) is str
        and selector.positive(x.get("number")) and x.get("name") in set(wanted)|wrappers and fields(x,{"status":"completed"})
        and x.get("conclusion") in ("success","skipped") for x in steps),"ROLE_STEPS")
    need(len({x["name"] for x in steps})==len(steps) and [x["number"] for x in steps]==sorted({x["number"] for x in steps}),"ROLE_STEP_DUPLICATE")
    matches=[r for r in steps if r["name"] in wanted];need([r["name"] for r in matches]==wanted and all(r["conclusion"]=="success" for r in matches),"ROLE_STEP_CONCLUSION")
    need(job.get("labels")==[expected_job["runs-on"]] and type(job.get("runner_name")) is str and job["runner_name"].startswith("GitHub Actions"),"RUNNER_ROLE")
    last=window[0]
    for step in matches:
        a,b=transport.timestamp(step.get("started_at")),transport.timestamp(step.get("completed_at"))
        need(last<=a<=b<=window[1],"STEP_WINDOW");last=b
    upload=matches[-1];need(upload["name"]=="Preserve sanitized route diagnostic (HOLD)","UPLOAD_STEP")
    return transport.timestamp(upload["started_at"]),transport.timestamp(upload["completed_at"])


def artifact_member(raw,member):
    need(type(raw) is bytes and 0<len(raw)<=MAX_ZIP,"ZIP_BOUND")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members=archive.infolist();need(len(members)==1,"ZIP_MEMBERS");item=members[0];mode=item.external_attr>>16
        need(item.filename==member and not item.is_dir() and not item.flag_bits&1 and stat.S_IFMT(mode) in (0,stat.S_IFREG)
            and item.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED) and 0<item.file_size<=MAX_MEMBER
            and 0<item.compress_size<=MAX_ZIP and item.file_size<=rest.MAX_ZIP_EXPANSION_RATIO*item.compress_size,"ZIP_MEMBER")
        ranges=rest._strict_zip32_envelope(raw,archive,members)
        if item.compress_type==zipfile.ZIP_DEFLATED:
            start,end=ranges[item.filename];rest._deflate_consumes_exact_zip_bytes(raw,start,end,item.file_size)
        else:need(item.compress_size==item.file_size,"ZIP_STORED")
        payload=archive.read(item);need(len(payload)==item.file_size,"ZIP_LENGTH")
    value=rest.load_unique_json(payload);need(type(value) is dict and selector.canonical(value)+b"\n"==payload,"DIAGNOSTIC_BYTES")
    return payload,value


def verify_with_client(client, *, expected, manifest, verification, sources, policy, workflow_raw, prior_live_event=None):
    """Pure verification of API-shaped records; injected clients are untrusted.

    The caller must independently establish candidate/run coordinates and
    reviewed source pins. Explicit prior_live_event is accepted only for the
    exact historical run and must come from the independently authenticated
    current runner pull_request event. The default same-run contract is
    unchanged. Only verify_official_readonly instantiates the exact pinned
    GitHub REST transport. No source or runtime authority is returned.
    """
    try:
        expected_identity(expected);declared=independent_declarations(manifest,verification,sources,policy)
        custody,_,_,_=catalog.validate_row(manifest,**verification);ci_pin=custody["current_source_sha256"][selector.WORKFLOW]
        need(type(workflow_raw) is bytes and hashlib.sha256(workflow_raw).hexdigest()==ci_pin,"SOURCE_WORKFLOW")
        from scripts import rc6_workflow_authority_guard as guard
        actual=guard._ancestor_boundary_v3_yaml_bytes(workflow_raw);base=selector.project_previous_ci(actual)
        need(selector.project_previous_ci_bytes(workflow_raw) and actual["jobs"].keys()>=jobs_contract.JOB_KEYS,"SOURCE_GRAPH")
        fixed=jobs_contract.diagnostic_jobs(base);need(all(actual["jobs"][k]==v for k,v in fixed.items()),"DIAGNOSTIC_GRAPH")
        snapshots={};prior_binding={}
        def observe(path):
            data=transport.record(client,path);snapshots[path]=data;return data
        workflow=observe("/actions/workflows/ci.yml")
        need(selector.positive(workflow.get("id")) and fields(workflow,{"name":transport.WORKFLOW_NAME,"path":selector.WORKFLOW,"state":"active"}),"WORKFLOW")
        if prior_live_event is not None:
            need(fields(expected,PRIOR_EXACT) and fields(workflow,{"id":PRIOR_WORKFLOW_ID}),"EXACT_PRIOR_ONLY")
        run_path=f'/actions/runs/{expected["run_id"]}';attempt_path=run_path+f'/attempts/{expected["run_attempt"]}'
        run,attempt=observe(run_path),observe(attempt_path)
        result,run_window=verify_run(run,expected,workflow["id"]);attempt_result,window=verify_run(attempt,expected,workflow["id"])
        need(result==attempt_result and run_window[0]<=window[0]<window[1]<=run_window[1],"ATTEMPT_WINDOW")
        commit=observe("/git/commits/"+expected["candidate_sha"])
        need(fields(commit,{"sha":expected["candidate_sha"]}) and fields(commit.get("tree"),{"sha":expected["candidate_tree"]}),"TREE")
        transport.workflow_bytes(client,expected["candidate_sha"],ci_pin)
        if expected["event"]=="pull_request":
            if prior_live_event is None:
                def pull(snapshot):
                    pr=[p for p in snapshot.get("pull_requests",[]) if fields(p,{"number":expected["pull_number"]})]
                    need(len(pr)==1 and fields(pr[0].get("head"),{"sha":expected["candidate_sha"]}) and type(pr[0].get("base")) is dict
                         and selector.sha(pr[0]["base"].get("sha")),"PULL_IDENTITY");return pr[0]["base"]["sha"]
                base_sha=pull(attempt);need(pull(run)==base_sha,"PULL_SNAPSHOT")
                merge=observe("/git/commits/"+expected["workflow_sha"]);parents=merge.get("parents")
                need(fields(merge,{"sha":expected["workflow_sha"]}) and type(parents) is list and len(parents)==2
                     and fields(parents[0],{"sha":base_sha}) and fields(parents[1],{"sha":expected["candidate_sha"]}),"PULL_MERGE")
            else:
                merge=observe("/git/commits/"+expected["workflow_sha"])
                prior_binding={"prior_pull_binding":verify_prior_pull(run,attempt,merge,expected,prior_live_event)}
            transport.workflow_bytes(client,expected["workflow_sha"],ci_pin)
        rows=transport.listing(observe(attempt_path+"/jobs?per_page=100"),"jobs")
        def one(name):
            matches=[x for x in rows if x.get("name")==name];need(len(matches)==1,"JOB_MISSING_OR_DUPLICATE");return matches[0]
        originals={};windows={}
        for name in transport.NEEDED_JOBS:
            originals[name],windows[name]=verify_job(one(name),expected,window)
        infra="Infrastructure preflight";app="Repository tests / application when present"
        need(originals[infra]=="success" and (result!="success" or all(v=="success" for v in originals.values())),"CORE_JOB_CONCLUSION")
        need(all(windows[infra][1]<=windows[n][0] for n in originals if n!=infra)
             and all(windows[n][1]<=windows[app][0] for n in originals if n!=app),"PARENT_JOB_ORDER")
        artifacts=observe(run_path+"/artifacts?per_page=100");transport.listing(artifacts,"artifacts")
        role_results={};ids=set()
        for role,(key,member) in ROLES.items():
            expected_job=fixed[key];job=one(expected_job["name"]);_,job_window=verify_job(job,expected,window,diagnostic=True)
            need(windows[infra][1]<=job_window[0],"DIAGNOSTIC_JOB_ORDER")
            upload_window=verify_role_steps(job,expected_job,job_window)
            name=f'rc6-v3-route-{role}-{expected["run_id"]}-{expected["run_attempt"]}'
            listed=rest._select_attempt_artifact(artifacts,name);detail=observe(f'/actions/artifacts/{listed["id"]}')
            aid,digest,size=rest._artifact_identity(artifacts,detail,name=name,sha=expected["candidate_sha"],run_id=expected["run_id"],attempt_window=window)
            need(aid not in ids and 0<size<=MAX_ZIP and fields(detail.get("workflow_run"),{"repository_id":transport.REPO_ID,"head_repository_id":transport.REPO_ID}),"ARTIFACT_ROLE")
            ids.add(aid);created,updated=(transport.timestamp(detail[k]) for k in ("created_at","updated_at"))
            need(job_window[0]<created<=updated<=job_window[1] and upload_window[0]<=created<=updated<=upload_window[1],"UPLOAD_WINDOW")
            raw=client.get_zip(aid);need(type(raw) is bytes and len(raw)==size and hashlib.sha256(raw).hexdigest()==digest,"ARTIFACT_DIGEST")
            payload,value=artifact_member(raw,member);verified=verify_role(value,role=role,expected=expected,declared=declared[role])
            role_results[role]={**verified,"artifact_id":aid,"archive_sha256":digest,"member_sha256":hashlib.sha256(payload).hexdigest(),
                "job_id":job["id"],"artifact_job_binding":"TIMESTAMP_AND_GRAPH_MATCH_ONLY"}
        # Reobserve completed metadata after both immutable archive reads. A
        # rerun, expiry, changed listing, role swap or other drift blocks.
        for path,before in snapshots.items():need(transport.record(client,path)==before,"REST_DRIFT")
        transport.workflow_bytes(client,expected["candidate_sha"],ci_pin)
        if expected["event"]=="pull_request":transport.workflow_bytes(client,expected["workflow_sha"],ci_pin)
        return {"schema":"rc6.v3-route-diagnostic-receipt.v2","state":"SAME_RUN_DIAGNOSTIC_EVIDENCE_MATCH_ONLY","run_conclusion":result,
            "parent_job_conclusions":originals,"roles":role_results,"run_id":expected["run_id"],"run_attempt":expected["run_attempt"],
            "candidate_sha":expected["candidate_sha"],"candidate_tree":expected["candidate_tree"],"workflow_sha":expected["workflow_sha"],
            "remote_authentication":"CALLER_CLIENT_MUST_BE_TRUSTED","legacy_parent_suite_equivalence":"NO_VERIFICADO","runtime":"NO_VERIFICADO",**prior_binding,**FALSE}
    except Hold:raise
    except Exception:raise Hold("V3_DIAGNOSTIC_RECEIPT_UNVERIFIED") from None


def verify_official_readonly(token, **arguments):
    """Use only pinned GitHub read-only transport; token never exported.

    This remains diagnosis, not a trusted protected admission entrypoint. A
    caller with independently reviewed source and run identity supplies token.
    """
    try:
        result=verify_with_client(rest.GitHubReadOnlyREST(token),**arguments)
        return {**result,"remote_authentication":"PINNED_GITHUB_READONLY_REST_TRANSPORT","state":"OFFICIAL_DIAGNOSTIC_EVIDENCE_MATCH_ONLY"}
    except Exception:raise Hold("V3_DIAGNOSTIC_RECEIPT_OFFICIAL_UNVERIFIED") from None
