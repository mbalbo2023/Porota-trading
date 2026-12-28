"""Proposed two-overlap role-key handshake; SYNTHETIC DOCUMENTARY ONLY.

No real workflow, key generation, network, certificate verifier, attestation
issuer, artifact ZIP acquisition, or admission. The fixture-only claimed
signer fields are *not* a verified attestation, even if every field and subject
digest matches. A live sender must separately authenticate recipient key
provenance before sealing any private bytes. Same-run artifact name/time
metadata alone cannot identify an uploader when jobs overlap.

Provider documentation: GitHub Actions artifact REST responses identify the
run and head, not the uploader job; role-specific reusable-workflow signing
can bind a subject digest, but Sigstore's GitHub RunInvocationURI identifies
run/attempt, not a numeric job certificate. This comparator deliberately
cannot certify either datum or establish physical custody.
https://docs.github.com/en/rest/actions/artifacts
https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/increase-security-rating
https://github.com/sigstore/fulcio/blob/main/docs/oid-info.md

"""
from __future__ import annotations

import hashlib
import re

from scripts import rc6_dual_suite_plan as dual
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

REPO = dual.REPO
REPO_ID = 1338680554
OWNER, OWNER_ID = "mbalbo2023", 151845499
PURPOSE = "SYNTHETIC_ONLY_NO_AUTHORITY"
TRUST_SCHEMA = "rc6.synthetic-role-key-handshake-trust.v1"
SUBJECT_SCHEMA = "rc6.synthetic-role-key-handshake-subject.v1"
CLAIM_SCHEMA = "rc6.synthetic-role-signer-claim.v1"

# Hypothetical, distinct fixture-only paths. These files do NOT exist; do
# not conflate the design or supplied fixtures with actual GitHub workflows.
WORKFLOW_PATH = ".github/workflows/rc6-synthetic-role-key-handshake-readonly.yml"
WORKFLOW_NAME = "RC6 synthetic role-key handshake (HOLD)"
ROLES = ("COLLECTOR", "CUSTODIAN", "EXECUTOR", "ISSUER", "CONSUMER", "SUMMARY")
ROLE_PATHS = {role: f".github/workflows/rc6-synthetic-role-key-{role.lower()}-readonly.yml"
              for role in ROLES}
KEY_ROLES = ("CUSTODIAN", "EXECUTOR", "ISSUER")
PRODUCERS = ("COLLECTOR", "CUSTODIAN", "EXECUTOR", "ISSUER")
PHASES = ("HISTORICAL", "CURRENT")
NEXT = dict(zip(PRODUCERS, (*KEY_ROLES, None)))
NEEDS = {"COLLECTOR": (), "CUSTODIAN": (), "EXECUTOR": ("COLLECTOR",),
         "ISSUER": ("CUSTODIAN",), "CONSUMER": PRODUCERS, "SUMMARY": ("CONSUMER",)}
KEY_STEP = "Publish synthetic recipient-key readiness"
PROCESS_STEP = "Process synthetic fixture after predecessor"
PUBLISH_STEP = "Publish synthetic fixture commitment"
STEPS = {"COLLECTOR": (PROCESS_STEP, PUBLISH_STEP),
         **{role: (KEY_STEP, PROCESS_STEP, PUBLISH_STEP) for role in KEY_ROLES},
         "CONSUMER": ("Compare synthetic fixture commitments only",),
         "SUMMARY": ("Terminal HOLD, never release authority",)}
MAX_SUBJECT = 8192
NON_AUTHORITY = {
    "attestation_signature_verified": False, "attestation_origin_authenticated": False,
    "numeric_job_certificate_verified": False, "artifact_zip_verified": False,
    "recipient_key_authenticity_verified": False, "physical_custody_certified": False,
    "hosted_identity_verified": False, "candidate_execution_verified": False,
    "online_key_admission": False, "release_authority": False, "artifact_admission": False,
    "application_exclusions_activated": False, "runtime_authority": False, "automatic_go": False,
}


class HandshakeHold(ValueError):
    """Sanitized fixed error code: no subject, claim or artifact bytes."""


def require(condition, reason):
    if not condition:
        raise HandshakeHold("CONTROL_ROLE_KEY_HANDSHAKE_" + reason)


def _exact(value, keys):
    return type(value) is dict and set(value) == set(keys)


def _pin(value, length):
    return type(value) is str and re.fullmatch("[0-9a-f]{%d}" % length, value) is not None and any(
        c != "0" for c in value)


def _id(value):
    return type(value) is int and 0 < value < 2**63


def _same(a,b):
    return dual.canonical_digest(a) == dual.canonical_digest(b)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _time(value):
    return rest._utc_timestamp(value, "CONTROL_ROLE_KEY_HANDSHAKE_TIMESTAMP")


def subject_name(role, kind):
    require((role in KEY_ROLES and kind == "KEY_READY")
            or (role in PRODUCERS and kind == "PUBLISHED_FIXTURE"), "SUBJECT_ROLE")
    return f"rc6-synthetic-{role.lower()}-{kind.lower().replace('_','-')}.json"


def _pins(expected, trust):
    keys = {"repository","repository_id","main_sha","main_tree_sha","candidate_sha",
            "candidate_tree_sha","plan_sha256","run_id","run_attempt"}
    require(_exact(expected,keys) and expected["repository"] == REPO
            and type(expected["repository_id"]) is int and expected["repository_id"] == REPO_ID
            and all(_pin(expected[key],40) for key in ("main_sha","main_tree_sha","candidate_sha","candidate_tree_sha"))
            and _pin(expected["plan_sha256"],64) and _id(expected["run_id"])
            and type(expected["run_attempt"]) is int and expected["run_attempt"] == 1, "EXPECTED_IDENTITY")
    require(_exact(trust,{"schema","identity","workflow_id","role_job_ids","role_job_names","source_pins","subject_pins"})
            and trust["schema"] == TRUST_SCHEMA and _same(trust["identity"],expected)
            and _id(trust["workflow_id"]), "TRUST_ENVELOPE")
    ids,names,pins=trust["role_job_ids"],trust["role_job_names"],trust["source_pins"]
    require(_exact(ids,ROLES) and all(_id(v) for v in ids.values()) and len(set(ids.values())) == len(ROLES)
            and _exact(names,ROLES) and all(type(v) is str and 0 < len(v) <= 512 for v in names.values())
            and len(set(names.values())) == len(ROLES), "ROLE_PINS")
    require(_exact(pins,{WORKFLOW_PATH,*ROLE_PATHS.values()})
            and all(_exact(row,{"blob_sha","sha256"}) and _pin(row["blob_sha"],40)
                    and _pin(row["sha256"],64) for row in pins.values()), "SOURCE_PINS")
    subjects={subject_name(r,"KEY_READY") for r in KEY_ROLES}|{subject_name(r,"PUBLISHED_FIXTURE") for r in PRODUCERS}
    require(_exact(trust["subject_pins"],subjects)
            and all(_pin(digest,64) for digest in trust["subject_pins"].values()),"SUBJECT_PINS")


def _yaml(raw):
    # Inspect only the proposed static fixture graph. No arbitrary YAML tags,
    # object construction, aliases, duplicate keys or unbounded document.
    import yaml
    class UniqueBaseLoader(yaml.BaseLoader):
        pass
    def mapping(loader,node):
        result={}
        for key,value in node.value:
            require(isinstance(key,yaml.ScalarNode) and key.value not in result, "SOURCE_YAML")
            result[key.value]=loader.construct_object(value,deep=True)
        return result
    UniqueBaseLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,mapping)
    require(type(raw) is bytes and 0 < len(raw) <= 128*1024, "SOURCE_YAML")
    text=raw.decode("utf-8")
    try:
        require(not any(isinstance(token,(yaml.AliasToken,yaml.AnchorToken,yaml.TagToken))
                        for token in yaml.scan(text)), "SOURCE_YAML")
        doc=yaml.load(text,Loader=UniqueBaseLoader)
    except (yaml.YAMLError,RecursionError):
        raise HandshakeHold("CONTROL_ROLE_KEY_HANDSHAKE_SOURCE_YAML") from None
    require(type(doc) is dict, "SOURCE_YAML")
    return doc


def _sources(expected,trust,obs):
    pins=trust["source_pins"]
    require(_exact(obs["sources"],pins), "SOURCE_SET")
    docs={}
    for path,pin in pins.items():
        contents=obs["sources"][path]
        raw=dual._contents_bytes(contents,path)
        require(contents["sha"]==pin["blob_sha"] and _sha(raw)==pin["sha256"], "SOURCE_BYTE_PIN")
        docs[path]=_yaml(raw)
    caller=docs[WORKFLOW_PATH]
    require(caller.get("name")==WORKFLOW_NAME and _exact(caller.get("on"),{"workflow_dispatch"})
            and _exact(caller.get("jobs"),{r.lower() for r in ROLES}), "CALLER_GRAPH")
    for role in ROLES:
        job=caller["jobs"][role.lower()]
        require(type(job) is dict and job.get("uses")=="./"+ROLE_PATHS[role]
                and not {"runs-on","strategy","steps"}&set(job), "ROLE_SOURCE")
        needs=job.get("needs",[])
        if type(needs) is str: needs=[needs]
        require(type(needs) is list and len(needs)==len(NEEDS[role])
                and set(needs)=={r.lower() for r in NEEDS[role]}, "CALLER_DEPENDENCIES")
        if role=="SUMMARY":
            require(job.get("if")=="${{ always() }}", "SUMMARY_REQUIRED")
        doc=docs[ROLE_PATHS[role]]
        require(_exact(doc.get("on"),{"workflow_call"}) and _exact(doc.get("jobs"),{"role"}),
                "ROLE_SOURCE")
        row=doc["jobs"]["role"]
        require(type(row) is dict and row.get("runs-on")=="ubuntu-26.04"
                and not {"strategy","uses","needs"} & set(row), "ROLE_SOURCE")
        steps=row.get("steps")
        require(type(steps) is list and 0<len(steps)<=100
                and all(type(s) is dict for s in steps), "ROLE_STEPS")
        names=[s.get("name") for s in steps]
        require(all(names.count(name)==1 for name in STEPS[role])
                and [names.index(name) for name in STEPS[role]]==sorted(names.index(name) for name in STEPS[role]),
                "ROLE_STEPS")
        if role=="SUMMARY":
            require(steps[names.index(STEPS[role][-1])].get("run")=="exit 79", "SUMMARY_REQUIRED")
    ref=obs["main_ref"]
    require(type(ref) is dict and ref.get("ref")=="refs/heads/main"
            and type(ref.get("object")) is dict and ref["object"].get("type")=="commit"
            and ref["object"].get("sha")==expected["main_sha"], "MAIN_REF")
    for field,sha,tree in (("main_commit",expected["main_sha"],expected["main_tree_sha"]),
                           ("candidate_commit",expected["candidate_sha"],expected["candidate_tree_sha"])):
        row=obs[field]
        require(type(row) is dict and row.get("sha")==sha and type(row.get("tree")) is dict
                and row["tree"].get("sha")==tree, "SOURCE_TREE")
    raw_plan=dual._contents_bytes(obs["plan_source"],dual.POLICY)
    require(dual.canonical_digest(dual.strict_json(raw_plan))==expected["plan_sha256"], "PLAN_PIN")
    wf=obs["workflow"]
    require(type(wf) is dict and _id(wf.get("id")) and wf["id"]==trust["workflow_id"]
            and wf.get("path")==WORKFLOW_PATH and wf.get("name")==WORKFLOW_NAME
            and wf.get("state")=="active", "WORKFLOW_IDENTITY")


def _run_jobs(expected,trust,obs):
    ids,names=trust["role_job_ids"],trust["role_job_names"]
    for row in (obs["run"],obs["attempt"]):
        require(type(row) is dict and _id(row.get("id")) and row["id"]==expected["run_id"]
                and type(row.get("run_attempt")) is int and row["run_attempt"]==1
                and _id(row.get("workflow_id")) and row["workflow_id"]==trust["workflow_id"]
                and row.get("head_sha")==expected["main_sha"] and row.get("head_branch")=="main"
                and row.get("name")==WORKFLOW_NAME and row.get("event")=="workflow_dispatch"
                and rest._workflow_path_exact(row.get("path"),WORKFLOW_PATH,branch="main",sha=expected["main_sha"])
                and row.get("status")=="completed" and row.get("conclusion")=="failure"
                and all(type(row.get(k)) is dict and row[k].get("full_name")==REPO
                        and type(row[k].get("id")) is int and row[k]["id"]==REPO_ID
                        for k in ("repository","head_repository"))
                and all(type(row.get(k)) is dict and row[k].get("login")==OWNER
                        and type(row[k].get("id")) is int and row[k]["id"]==OWNER_ID
                        for k in ("actor","triggering_actor")), "RUN_IDENTITY")
    run,attempt=obs["run"],obs["attempt"]
    start=_time(attempt["run_started_at"])
    require(_time(attempt["created_at"])==_time(run["created_at"])<=start
            and _time(run["run_started_at"])==start, "RUN_WINDOW")
    jobs=obs["jobs"]
    require(type(jobs) is dict and type(jobs.get("total_count")) is int
            and jobs["total_count"]==len(ROLES) and type(jobs.get("jobs")) is list
            and len(jobs["jobs"])==len(ROLES), "JOB_SET")
    by_name={}
    for row in jobs["jobs"]:
        require(type(row) is dict and type(row.get("name")) is str and row["name"] in names.values()
                and row["name"] not in by_name and _id(row.get("id"))
                and _id(row.get("run_id")) and row["run_id"]==expected["run_id"]
                and type(row.get("run_attempt")) is int and row["run_attempt"]==1
                and row.get("head_sha")==expected["main_sha"], "JOB_IDENTITY")
        by_name[row["name"]]=row
    bounds={}; windows={}
    for role in ROLES:
        row=by_name[names[role]]
        conclusion="failure" if role=="SUMMARY" else "success"
        require(row["id"]==ids[role] and row.get("status")=="completed"
                and row.get("conclusion")==conclusion, "JOB_RESULT")
        began,ended=_time(row["started_at"]),_time(row["completed_at"])
        require(start < began < ended, "JOB_WINDOW")
        bounds[role]=(began,ended)
        steps=row.get("steps")
        require(type(steps) is list and 0<len(steps)<=100
                and all(type(s) is dict and type(s.get("name")) is str
                        and _id(s.get("number")) for s in steps)
                and len({s["number"] for s in steps})==len(steps), "STEP_SET")
        last_end=began; last_num=0; windows[role]={}
        for name in STEPS[role]:
            matches=[s for s in steps if s["name"]==name]
            require(len(matches)==1,"STEP_SET")
            step=matches[0]
            sb,se=_time(step["started_at"]),_time(step["completed_at"])
            require(step.get("status")=="completed" and step.get("conclusion")==conclusion
                    and last_end < sb < se <= ended and step["number"]>last_num, "STEP_WINDOW")
            windows[role][name]=(sb,se)
            last_end,last_num=se,step["number"]
    # Job readiness overlap is expected; only two roles may be alive at
    # once. Actual application processing remains serial after predecessor.
    for role,needs in NEEDS.items():
        require(all(bounds[dep][1] < bounds[role][0] for dep in needs), "DAG_WINDOW")
    active=0; maximum=0
    for _,delta in sorted((t,delta) for began,ended in bounds.values()
                          for t,delta in ((began,1),(ended,-1))):
        active+=delta; maximum=max(maximum,active)
    require(active==0 and maximum==2, "OVERLAP_WINDOW")
    for i,role in enumerate(PRODUCERS):
        if i:
            predecessor=PRODUCERS[i-1]
            require(bounds[predecessor][1] < windows[role][PROCESS_STEP][0], "PROCESSING_ORDER")
        recipient=NEXT[role]
        if recipient:
            ready=windows[recipient][KEY_STEP][1]
            require(bounds[recipient][0] < bounds[role][1]
                    and ready < windows[role][PUBLISH_STEP][0], "KEY_READY_ORDER")
            if role=="COLLECTOR":
                require(ready < windows[role][PROCESS_STEP][0], "KEY_READY_ORDER")
    require(all(_time(row["updated_at"])>=bounds["SUMMARY"][1] for row in (run,attempt)), "RUN_WINDOW")
    return windows,maximum


def _subject(raw,role,kind,expected,trust,keys):
    require(type(raw) is bytes and 0<len(raw)<=MAX_SUBJECT,"SUBJECT_BYTES")
    value=dual.strict_json(raw)
    base={"schema":SUBJECT_SCHEMA,"purpose":PURPOSE,"identity":expected,"role":role,
          "role_job_id":trust["role_job_ids"][role],"kind":kind,"role_workflow_path":ROLE_PATHS[role]}
    require(_exact(value,set(base)|set(keys))
            and all(_same(value[k],v) for k,v in base.items())
            and dual.canonical_digest(value)==_sha(raw), "SUBJECT_BINDING")
    return value


def _claim(expected,role,name,raw,claim,window):
    # This is an explicit *unverified* synthetic projection of fields a
    # future verified bundle must supply. Never accept 'signature verified',
    # a custom claimed numeric job certificate, a copied artifact name/time,
    # or an untrusted boolean in lieu of a cryptographic verifier.
    fields={"schema":CLAIM_SCHEMA,"signature_state":"NO_VERIFICADO",
            "subject_name":name,"subject_sha256":_sha(raw),
            "signer_workflow":REPO+"/"+ROLE_PATHS[role],"signer_digest":expected["main_sha"],
            "source_repository":REPO,"source_repository_id":REPO_ID,"source_ref":"refs/heads/main",
            "source_digest":expected["main_sha"],"caller_workflow":REPO+"/"+WORKFLOW_PATH,
            "run_invocation_uri":f"https://github.com/{REPO}/actions/runs/{expected['run_id']}/attempts/1",
            "oidc_issuer":"https://token.actions.githubusercontent.com","runner_environment":"github-hosted"}
    require(_exact(claim,set(fields)|{"claimed_at"})
            and all(_same(claim[k],v) for k,v in fields.items()), "UNVERIFIED_SIGNER_PROJECTION")
    require(window[0] < _time(claim["claimed_at"]) <= window[1],"CLAIM_WINDOW")


def _subjects(expected,trust,obs,windows):
    keys={subject_name(role,"KEY_READY"):role for role in KEY_ROLES}
    pubs={subject_name(role,"PUBLISHED_FIXTURE"):role for role in PRODUCERS}
    raw,claims=obs["subjects"],obs["signer_claims"]
    require(_exact(raw,set(keys)|set(pubs)) and _exact(claims,set(raw)),"SUBJECT_SET")
    require(all(type(value) is bytes and 0<len(value)<=MAX_SUBJECT
                and _sha(value)==trust["subject_pins"][name] for name,value in raw.items()),"SUBJECT_PIN")
    key_digests={}; used=set()
    for name,role in keys.items():
        value=_subject(raw[name],role,"KEY_READY",expected,trust,{"public_fixture_keys"})
        _claim(expected,role,name,raw[name],claims[name],windows[role][KEY_STEP])
        phase_keys=value["public_fixture_keys"]
        require(_exact(phase_keys,PHASES),"KEY_SET")
        for phase in PHASES:
            entry=phase_keys[phase]
            require(_exact(entry,{"hex","sha256"}) and _pin(entry["hex"],64)
                    and _pin(entry["sha256"],64) and _sha(bytes.fromhex(entry["hex"]))==entry["sha256"]
                    and entry["sha256"] not in used,"KEY_FIXTURE_BINDING")
            used.add(entry["sha256"])
        key_digests[role]=_sha(raw[name])
    previous=None
    for name,role in pubs.items():
        value=_subject(raw[name],role,"PUBLISHED_FIXTURE",expected,trust,
                       {"recipient_role","recipient_key_subject_sha256","predecessor_subject_sha256","fixture_payload_sha256"})
        _claim(expected,role,name,raw[name],claims[name],windows[role][PUBLISH_STEP])
        recipient=NEXT[role]
        require(value["recipient_role"]==recipient
                and value["recipient_key_subject_sha256"]==key_digests.get(recipient)
                and value["predecessor_subject_sha256"]==previous
                and _pin(value["fixture_payload_sha256"],64),"FIXTURE_CHAIN")
        previous=_sha(raw[name])


def compare_role_key_handshake(*,expected,trust,observed):
    """Compare completed fictional role transcript; never an online gate.

    No signature is verified; supplied claims are synthetic assertions,
    independently pinned source fields are not authenticated by this function,
    and actual artifact ZIP/uploader linkage, runner separation, private-key
    custody and numeric job certificate evidence are deliberately absent.
    The specific hypothetical graph and step names do not describe a live
    GitHub workflow. Caller must not use this document as execution evidence.
    """
    try:
        _pins(expected,trust)
        require(_exact(observed,{"sources","main_ref","main_commit","candidate_commit","plan_source",
                                "workflow","run","attempt","jobs","subjects","signer_claims"}),"OBSERVED_SET")
        _sources(expected,trust,observed)
        windows,maximum=_run_jobs(expected,trust,observed)
        _subjects(expected,trust,observed,windows)
        return {"schema":"rc6.synthetic-role-key-handshake-documentary.v1",
                "status":"SYNTHETIC_ROLE_KEY_HANDSHAKE_DOCUMENTARY_MATCH_ONLY",
                "trusted_provenance":"NO_VERIFICADO","run_id":expected["run_id"],"run_attempt":1,
                "observed_maximum_role_overlap":maximum,"source_bytes_match":True,
                "processing_windows_match":True,"claimed_signer_subject_fields_match":True,
                **NON_AUTHORITY}
    except HandshakeHold:
        raise
    except (dual.PartitionHold,rest.PostrunEvidenceRed,ValueError,KeyError,TypeError,
            AttributeError,OverflowError,RecursionError):
        raise HandshakeHold("CONTROL_ROLE_KEY_HANDSHAKE_UNVERIFIED") from None
