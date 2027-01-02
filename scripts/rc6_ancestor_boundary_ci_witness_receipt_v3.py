"""Read-only same-run witness provenance consumer; never grants selector/deploy GO.

All source pins and expected coordinates are supplied independently by a trusted
caller. Synthetic clients are testable, not authorized REST sessions. Workflow
receipt remains a prerequisite, not a proof of legacy parent-suite equivalence.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import stat
import zipfile
from scripts import rc6_ancestor_boundary_ci_selector_v3 as selector
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as catalog
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

PREFIX = "/repos/mbalbo2023/Porota-trading"
REPOSITORY = "mbalbo2023/Porota-trading"
REPO_ID = 1338680554
WORKFLOW_NAME = "CI — Porota Trading"
MAX_ZIP = 1024 * 1024
MAX_MEMBER = 512 * 1024
NEEDED_JOBS = {"Infrastructure preflight", "Isolated source product regression (no release artifact)",
               "Independent current and historical control regression", "Repository tests / application when present",
               selector.workflow_job()["name"]}


class Hold(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Hold("V3_CI_RECEIPT_"+reason)


def fields(row, wanted):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k] == v for k,v in wanted.items())


def repo(row):
    return fields(row,{"id":REPO_ID,"full_name":REPOSITORY})


def record(client, path):
    raw=selector.canonical(client.get_json(PREFIX+path))
    need(0<len(raw)<=4*1024*1024,"REST_BOUND")
    value=json.loads(raw); need(type(value) is dict,"REST_SHAPE"); return value


def listing(row, key):
    rows=row.get(key)
    need(type(rows) is list and type(row.get("total_count")) is int and 0<len(rows)<=100
         and row["total_count"]==len(rows) and all(type(r) is dict and selector.positive(r.get("id")) for r in rows)
         and len({r["id"] for r in rows})==len(rows),"LIST_INCOMPLETE")
    return rows


def timestamp(value):
    return rest._utc_timestamp(value,"V3_CI_RECEIPT_TIMESTAMP")


def authenticate_run(row, expected, workflow_id):
    need(fields(row,{"id":expected["run_id"],"workflow_id":workflow_id,"run_attempt":expected["run_attempt"],
                     "name":WORKFLOW_NAME,"head_sha":expected["candidate_sha"],"head_branch":expected["head_branch"],
                     "event":expected["event"],"status":"completed","conclusion":"success"})
         and repo(row.get("repository")) and repo(row.get("head_repository")),"RUN_IDENTITY")
    path=selector.WORKFLOW; branch=expected["head_branch"]
    variants={path,path+"@"+branch,path+"@refs/heads/"+branch,path+"@"+expected["candidate_sha"],path+"@"+expected["workflow_sha"]}
    if expected["event"]=="pull_request":variants.add(path+f'@refs/pull/{expected["pull_number"]}/merge')
    need(type(row.get("path")) is str and row["path"] in variants,"WORKFLOW_PATH")
    start,finish=timestamp(row.get("run_started_at")),timestamp(row.get("updated_at"))
    need(start<finish,"RUN_WINDOW")
    return start,finish


def workflow_bytes(client, ref, pin):
    row=record(client,"/contents/"+selector.WORKFLOW+"?ref="+ref)
    need(fields(row,{"path":selector.WORKFLOW,"type":"file","encoding":"base64"})
         and type(row.get("content")) is str and 0<len(row["content"])<=2*1024*1024,"WORKFLOW_CONTENT")
    flat=row["content"].replace("\n","")
    raw=base64.b64decode(flat,validate=True)
    blob=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
    need(fields(row,{"size":len(raw),"sha":blob}) and base64.b64encode(raw).decode()==flat
         and hashlib.sha256(raw).hexdigest()==pin,"WORKFLOW_BYTES")


def artifact_member(raw):
    need(type(raw) is bytes and 0<len(raw)<=MAX_ZIP,"ZIP_BOUND")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        members=archive.infolist();need(len(members)==1,"ZIP_MEMBERS"); item=members[0]
        mode=item.external_attr>>16
        need(item.filename==selector.WITNESS_FILE and not item.is_dir() and not item.flag_bits&1
            and (stat.S_IFMT(mode) in (0,stat.S_IFREG)) and item.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
            and 0<item.file_size<=MAX_MEMBER and 0<item.compress_size<=MAX_ZIP
            and item.file_size<=rest.MAX_ZIP_EXPANSION_RATIO*item.compress_size,"ZIP_MEMBER")
        ranges=rest._strict_zip32_envelope(raw,archive,members)
        if item.compress_type==zipfile.ZIP_DEFLATED:
            start,end=ranges[item.filename];rest._deflate_consumes_exact_zip_bytes(raw,start,end,item.file_size)
        else:need(item.compress_size==item.file_size,"ZIP_STORED")
        payload=archive.read(item); need(len(payload)==item.file_size,"ZIP_LENGTH")
    value=rest.load_unique_json(payload); need(type(value) is dict and selector.canonical(value)==payload,"WITNESS_BYTES")
    return payload,value


def verify_with_client(client, *, expected, manifest, verification, sources):
    """Bounded verification of exact API-shaped records; caller chooses trusted client."""
    try:
        selector.validate_identity(expected)
        row,_,_,_=catalog.validate_row(manifest,**verification)
        from scripts import rc6_a14_guard_transition as a14
        ci_pin=a14.effective(row["current_source_sha256"],a14.selector_transition(sources))[selector.WORKFLOW]
        workflow=record(client,"/actions/workflows/ci.yml")
        need(selector.positive(workflow.get("id")) and fields(workflow,{"name":WORKFLOW_NAME,"path":selector.WORKFLOW,"state":"active"}),"WORKFLOW")
        workflow_id=workflow["id"]; run_path=f'/actions/runs/{expected["run_id"]}'
        run=record(client,run_path); attempt=record(client,run_path+f'/attempts/{expected["run_attempt"]}')
        authenticate_run(run,expected,workflow_id); window=authenticate_run(attempt,expected,workflow_id)
        commit=record(client,"/git/commits/"+expected["candidate_sha"])
        need(fields(commit,{"sha":expected["candidate_sha"]}) and fields(commit.get("tree"),{"sha":expected["candidate_tree"]}),"TREE")
        workflow_bytes(client,expected["candidate_sha"],ci_pin)
        if expected["event"]=="pull_request":
            # A merge workflow can differ from the tested PR checkout. Require
            # exact trusted CI bytes on both and two fixed merge parents.
            pr=[p for p in attempt.get("pull_requests",[]) if fields(p,{"number":expected["pull_number"]})]
            need(len(pr)==1 and fields(pr[0].get("head"),{"sha":expected["candidate_sha"]}),"PULL_IDENTITY")
            base=pr[0].get("base");need(type(base) is dict and selector.sha(base.get("sha")),"PULL_BASE")
            merge=record(client,"/git/commits/"+expected["workflow_sha"])
            parents=merge.get("parents")
            need(fields(merge,{"sha":expected["workflow_sha"]}) and type(parents) is list and len(parents)==2
                and fields(parents[0],{"sha":base["sha"]}) and fields(parents[1],{"sha":expected["candidate_sha"]}),"PULL_MERGE")
            workflow_bytes(client,expected["workflow_sha"],ci_pin)
        jobs=listing(record(client,run_path+f'/attempts/{expected["run_attempt"]}/jobs?per_page=100'),"jobs")
        for name in NEEDED_JOBS:
            matches=[r for r in jobs if r.get("name")==name]
            need(len(matches)==1,"JOB_MISSING"); job=matches[0]
            need(fields(job,{"run_id":expected["run_id"],"run_attempt":expected["run_attempt"],"head_sha":expected["candidate_sha"],
                "status":"completed","conclusion":"success"}),"JOB_IDENTITY")
            need(window[0]<=timestamp(job.get("started_at"))<timestamp(job.get("completed_at"))<=window[1],"JOB_WINDOW")
            if name==selector.workflow_job()["name"]:
                expected_steps=[step["name"] for step in selector.workflow_job()["steps"]]
                steps=job.get("steps"); need(type(steps) is list and all(type(x) is dict for x in steps),"STEPS")
                matched=[r for r in steps if r.get("name") in expected_steps]
                need([r["name"] for r in matched]==expected_steps and all(fields(r,{"status":"completed","conclusion":"success"}) for r in matched),"STEPS_RED")
                witness_job=job
        artifacts=record(client,run_path+"/artifacts?per_page=100"); listing(artifacts,"artifacts")
        name=f'rc6-ancestor-boundary-v3-ci-witness-{expected["run_id"]}-{expected["run_attempt"]}'
        selected=rest._select_attempt_artifact(artifacts,name)
        detail=record(client,f'/actions/artifacts/{selected["id"]}')
        artifact_id,sha,size=rest._artifact_identity(artifacts,detail,name=name,sha=expected["candidate_sha"],run_id=expected["run_id"],attempt_window=window)
        need(0<size<=MAX_ZIP,"ZIP_BOUND")
        # Attempt creation window alone cannot prove job custody; also require
        # artifact creation within the witness job and exact repo association.
        need(timestamp(witness_job["started_at"])<timestamp(detail["created_at"])<=timestamp(witness_job["completed_at"])
             and fields(detail.get("workflow_run"),{"repository_id":REPO_ID,"head_repository_id":REPO_ID}),"ARTIFACT_JOB")
        raw=client.get_zip(artifact_id)
        need(type(raw) is bytes and len(raw)==size and hashlib.sha256(raw).hexdigest()==sha,"ARTIFACT_DIGEST")
        payload,value=artifact_member(raw)
        result=selector.verify_witness(value,expected=expected,manifest=manifest,verification=verification,sources=sources)
        return {**result,"state":"SAME_RUN_RECORDS_AND_WITNESS_BYTES_MATCH_ONLY","artifact_id":artifact_id,
                "artifact_sha256":sha,"witness_sha256":hashlib.sha256(payload).hexdigest(),"remote_authentication":"CALLER_CLIENT_MUST_BE_TRUSTED",
                "legacy_parent_suite_equivalence":"NO_VERIFICADO"}
    except Hold:raise
    except Exception:raise Hold("V3_CI_RECEIPT_UNVERIFIED") from None
