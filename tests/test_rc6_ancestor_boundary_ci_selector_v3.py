"""Synthetic selector/witness regressions; no GitHub runner or test fixture replay."""
from copy import deepcopy
from pathlib import Path
import json
import hashlib
import base64
import io
import zipfile
import subprocess
import tempfile
import os
import sys
from unittest.mock import patch
from scripts import rc6_ancestor_boundary_diagnostic_ci_jobs_v3 as D
from scripts import rc6_ancestor_boundary_route_diagnostic_v3 as DIAG
from scripts import rc6_ancestor_boundary_diagnostic_receipt_v3 as DR
from scripts import rc6_ancestor_boundary_node_routes_v3 as ROUTES
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as C
from scripts import rc6_ancestor_boundary_declaration_quorum_v3 as Q
from scripts import rc6_ancestor_boundary_ci_witness_receipt_v3 as R
import unittest
from scripts import rc6_ancestor_boundary_ci_selector_v3 as s
from scripts import rc6_ancestor_boundary_contract_v3 as a
from scripts import rc6_workflow_authority_guard as g
from scripts import rc6_ancestor_boundary_declaration_quorum_v3 as q

ROOT=Path(__file__).resolve().parents[1]


def report(paths, *, nodes=None):
    if nodes is None: nodes=[f"{p}::test_fixture_{i}" for i,p in enumerate(paths)]
    return {"schema":"rc6.v3-pytest-accounting.v1","collected":nodes,"selected":list(nodes),
            "phases":[[n,phase,"passed",False] for n in nodes for phase in ("setup","call","teardown")],
            "deselected":0,"collect_errors":0,"log_failures":0,"exit_code":0}


def synthetic_fixture(paths):
    sources={p:f"def test_fixture_{i}():\n    pass\n".encode() for i,p in enumerate(paths)}
    return sources,{p:hashlib.sha256(raw).hexdigest() for p,raw in sources.items()}


def summarize(r, paths):
    sources,pins=synthetic_fixture(paths)
    return s.summarize_partition(r,paths,sources=sources,pins=pins)


def historical_sources(mapping):
    from scripts import rc6_a14_guard_transition as a14
    sources=s.read_partition_sources(ROOT,mapping)
    for path,pin in mapping.items():
        if hashlib.sha256(sources[path]).hexdigest()!=pin:
            sources[path]=a14.historical_adapter_bytes(ROOT,path)
    return sources


def actual_fixture():
    manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
    verification=g._ancestor_boundary_v3_validation(managed=True)
    pins=s.exact_partition_pins(manifest,verification=verification,a14_transition=g._a14_route_transition(ROOT,managed=True))
    sources={"historical":historical_sources(pins["historical"]),"current":s.read_partition_sources(ROOT,pins["current"])}
    reports={}
    summaries={}
    for label,paths in (("historical",s.HISTORICAL_PATHS),("current",s.CURRENT_PATHS)):
        expected,_=q.declaration_inventory(sources[label],pins[label])
        reports[label]=report(paths,nodes=sorted(expected))
        summaries[label]=s.summarize_partition(reports[label],paths,sources=sources[label],pins=pins[label])
    value=s.witness(ident(),summaries["historical"],summaries["current"],sources=sources,pins=pins)
    return value,dict(expected=ident(),manifest=manifest,verification=verification,sources=sources),pins,reports


def ident():
    return {"repository":"mbalbo2023/Porota-trading","repository_id":1338680554,"workflow":s.WORKFLOW,"job":s.JOB,
            "candidate_sha":"a"*40,"candidate_tree":"b"*40,"workflow_sha":"c"*40,
            "event":"pull_request","head_branch":"candidate-v3","pull_number":1,"run_id":123,"run_attempt":2}


def env():
    i=ident()
    return {"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","GITHUB_REPOSITORY":i["repository"],
            "GITHUB_REPOSITORY_ID":str(i["repository_id"]),"GITHUB_JOB":s.JOB,"EXPECTED_CANDIDATE_SHA":i["candidate_sha"],
            "GITHUB_EVENT_NAME":"pull_request","GITHUB_WORKFLOW_REF":i["repository"]+"/"+s.WORKFLOW+"@refs/pull/1/merge",
            "GITHUB_RUN_ID":str(i["run_id"]),"GITHUB_RUN_ATTEMPT":str(i["run_attempt"]),
            "GITHUB_SHA":i["workflow_sha"],"GITHUB_WORKFLOW_SHA":i["workflow_sha"],
            "GITHUB_HEAD_REF":i["head_branch"],"GITHUB_REF":"refs/pull/1/merge"}


class TestSelectorWitness(unittest.TestCase):
    def test_fixed_exact_scope_no_skip_authority(self):
        plan=s.exact_plan();self.assertEqual(len(plan["legacy_modules"]),13);self.assertEqual(len(plan["current_modules"]),8)
        self.assertEqual(plan["legacy_source_sha"],a.BASE_SOURCE);self.assertEqual(plan["legacy_source_tree"],a.BASE_TREE)
        self.assertTrue(plan["same_run_witness_required"]);self.assertEqual(plan["legacy_product_coverage_change"],"NOT_ADMITTED")
        self.assertTrue(all(plan[k] is False for k in s.FALSE_FIELDS))

    def test_all_module_nodes_and_parent_phases_exact(self):
        r=report(s.HISTORICAL_PATHS);w=summarize(r,s.HISTORICAL_PATHS)
        self.assertEqual(w["modules"],dict.fromkeys(s.HISTORICAL_PATHS,1));self.assertEqual(w["collected"],w["executed"])
        self.assertNotIn("test_fixture_",json.dumps(w));self.assertEqual(w["skipped"],0)

    def test_collection_missing_extra_duplicate_deselected_and_red(self):
        for defect in ("missing", "extra", "duplicate", "deselect", "collect_error", "skip", "exit", "order", "bool"):
            r=report(s.CURRENT_PATHS)
            if defect=="missing":r["collected"].pop();r["selected"].pop();r["phases"]=r["phases"][:-3]
            if defect=="extra":r["collected"].append("tests/test_foreign.py::test_add");r["selected"].append(r["collected"][-1]);r["phases"]+=[[r["collected"][-1],p,"passed",False] for p in ("setup","call","teardown")]
            if defect=="duplicate":r["collected"].append(r["collected"][0]);r["selected"].append(r["collected"][0])
            if defect=="deselect":r["deselected"]=1
            if defect=="collect_error":r["collect_errors"]=1
            if defect=="skip":r["log_failures"]=1
            if defect=="exit":r["exit_code"]=1
            if defect=="order":r["selected"].reverse()
            if defect=="bool":r["deselected"]=False
            with self.subTest(defect=defect),self.assertRaises(s.Hold):summarize(r,s.CURRENT_PATHS)

    def test_phase_duplicates_fail_skip_xfail_partial(self):
        for defect in ("failed","skipped","xfail","dup","missing","unknown","bool"):
            r=report(s.HISTORICAL_PATHS)
            if defect in ("failed","skipped"):r["phases"][0][2]=defect
            if defect=="xfail":r["phases"][0][3]=True
            if defect=="dup":r["phases"][1]=r["phases"][0]
            if defect=="missing":r["phases"].pop()
            if defect=="unknown":r["phases"][0][1]="collection"
            if defect=="bool":r["phases"][0][3]=0
            with self.subTest(defect=defect),self.assertRaises(s.Hold):summarize(r,s.HISTORICAL_PATHS)

    def test_exact_runner_identity_non_secret(self):
        i=ident();self.assertEqual(s.identity(env(),current_sha=i["candidate_sha"],current_tree=i["candidate_tree"]),i)
        for key,bad in (("RUNNER_ENVIRONMENT","self-hosted"),("GITHUB_JOB","other"),("GITHUB_RUN_ID","0123"),("GITHUB_RUN_ATTEMPT","0"),("EXPECTED_CANDIDATE_SHA","c"*40),("GITHUB_TOKEN","SYNTHETIC"),("DO_HOST","SYNTHETIC"),("GITHUB_WORKFLOW_REF","wrong")):
            x=env();x[key]=bad
            with self.subTest(key=key),self.assertRaises(s.Hold):s.identity(x,current_sha=i["candidate_sha"],current_tree=i["candidate_tree"])

    def test_witness_shape_no_mutation_or_runtime_claim(self):
        w,opts,_,_=actual_fixture()
        self.assertEqual(s.verify_witness(w,**opts)["state"],"WITNESS_PINNED_DECLARATIONS_MATCH_ONLY")
        for defect in ("wrong_run","wrong_tree","scope","count","skip","claim","extra","boolean"):
            bad=deepcopy(w)
            if defect=="wrong_run":bad["identity"]["run_id"]+=1
            if defect=="wrong_tree":bad["identity"]["candidate_tree"]="c"*40
            if defect=="scope":bad["historical"]["modules"].pop(s.HISTORICAL_PATHS[0])
            if defect=="count":bad["current"]["executed"]+=1
            if defect=="skip":bad["current"]["skipped"]=1
            if defect=="claim":bad["selector_admission"]=True
            if defect=="extra":bad["trusted"]="synthetic"
            if defect=="boolean":bad["skip_authority"]=0
            with self.subTest(defect=defect),self.assertRaises(ValueError):s.verify_witness(bad,**opts)

    def test_actual_pinned_source_undercoverage_and_parameter_identity(self):
        w,opts,pins,reports=actual_fixture()
        self.assertEqual(w["historical"]["declaration_quorum"]["declared"],269)
        old=s.HISTORICAL_PATHS; raw=reports["historical"]
        args=dict(sources=opts["sources"]["historical"],pins=pins["historical"])
        # Pick one REAL declaration per module and mark every phase pass.
        one=[next(n for n in raw["collected"] if n.startswith(p+"::")) for p in old]
        with self.assertRaisesRegex(ValueError,"V3_DECLARATION_COVERAGE"):
            s.summarize_partition(report(old,nodes=one),old,**args)
        with self.assertRaisesRegex(ValueError,"V3_DECLARATION_COVERAGE"):
            s.summarize_partition(report(old,nodes=raw["collected"][:-1]+[one[0]+"_invented"]),old,**args)
        nodes=raw["collected"][1:]+[raw["collected"][0]+"[p1]",raw["collected"][0]+"[p2]"]
        summary=s.summarize_partition(report(old,nodes=nodes),old,**args)
        self.assertEqual(summary["collected"],270)
        self.assertEqual(summary["declaration_quorum"]["declared"],269)
        self.assertNotIn("[p1]",json.dumps(summary))
        for p in old:
            corrupt=dict(args["sources"],**{p:args["sources"][p]+b"# drift"})
            with self.assertRaisesRegex(ValueError,"V3_DECLARATION_SOURCE_PIN"):
                s.summarize_partition(raw,old,sources=corrupt,pins=args["pins"])

    def test_consumer_rejects_old_schema_and_forged_declaration_summary(self):
        w,opts,_,_=actual_fixture()
        for defect in ("old_schema","source_digest","source_pins","missing_declaration","invented_declaration",
                       "zero_count","bool_count","miscount","collection_digest","declare_count","authority","scope"):
            bad=deepcopy(w); detail=bad["historical"]["declaration_quorum"]
            counts=detail["declaration_node_counts"]; key=next(iter(counts))
            if defect=="old_schema":bad["schema"]="rc6.v3-ci-selector-witness.v1";bad["historical"].pop("declaration_quorum")
            if defect=="source_digest":detail["source_declarations_sha256"]="1"*64
            if defect=="source_pins":detail["source_pins_sha256"]="1"*64
            if defect=="missing_declaration":counts.pop(key)
            if defect=="invented_declaration":counts["e"*64]=counts.pop(key)
            if defect=="zero_count":counts[key]=0
            if defect=="bool_count":counts[key]=True
            if defect=="miscount":counts[key]+=1
            if defect=="collection_digest":detail["collected_nodes_sha256"]="f"*64
            if defect=="declare_count":detail["declared"]-=1
            if defect=="authority":detail["selector_admission"]=True
            if defect=="scope":detail["declaration_modules"].pop(s.HISTORICAL_PATHS[0])
            with self.subTest(defect=defect),self.assertRaises(ValueError):s.verify_witness(bad,**opts)
        changed=deepcopy(opts);changed["verification"]["expected_revision_sha256"]="f"*64
        with self.assertRaises(ValueError):s.verify_witness(w,**changed)
        changed=deepcopy(opts);changed["sources"]["current"].pop(s.CURRENT_PATHS[0])
        with self.assertRaises(ValueError):s.verify_witness(w,**changed)

    def test_rest_same_run_artifact_bytes_and_negative_provenance(self):
        value,opts,_,_=actual_fixture(); raw=s.canonical(value); expected=opts["expected"]
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_DEFLATED) as archive:archive.writestr(s.WITNESS_FILE,raw)
        packed=buf.getvalue(); sha=hashlib.sha256(packed).hexdigest(); workflow_id=9; runid=expected["run_id"]
        repo={"id":R.REPO_ID,"full_name":R.REPOSITORY}; at={"id":runid,"workflow_id":workflow_id,"run_attempt":2,
           "name":R.WORKFLOW_NAME,"head_sha":expected["candidate_sha"],"head_branch":expected["head_branch"],"event":"pull_request",
           "status":"completed","conclusion":"success","repository":repo,"head_repository":repo,"path":s.WORKFLOW,
           "run_started_at":"2026-12-31T12:00:00Z","updated_at":"2026-12-31T12:30:00Z",
           "pull_requests":[{"number":1,"head":{"sha":expected["candidate_sha"]},"base":{"sha":"d"*40}}]}
        jobs=[]
        for i,name in enumerate(sorted(R.NEEDED_JOBS),1):
            job={"id":i,"name":name,"run_id":runid,"run_attempt":2,"head_sha":expected["candidate_sha"],"status":"completed","conclusion":"success",
                 "started_at":"2026-12-31T12:05:00Z","completed_at":"2026-12-31T12:25:00Z"}
            if name==s.workflow_job()["name"]:
                job["steps"]=[{"name":x["name"],"status":"completed","conclusion":"success"} for x in s.workflow_job()["steps"]]
                witness_job=i-1
            jobs.append(job)
        artifact={"id":77,"name":f"rc6-ancestor-boundary-v3-ci-witness-{runid}-2","expired":False,"size_in_bytes":len(packed),"digest":"sha256:"+sha,
             "created_at":"2026-12-31T12:10:00Z","updated_at":"2026-12-31T12:11:00Z",
             "workflow_run":{"id":runid,"head_sha":expected["candidate_sha"],"repository_id":R.REPO_ID,"head_repository_id":R.REPO_ID}}
        ci=(ROOT/s.WORKFLOW).read_bytes(); ci_row={"path":s.WORKFLOW,"type":"file","encoding":"base64","content":base64.b64encode(ci).decode(),"size":len(ci),
                 "sha":hashlib.sha1(b"blob "+str(len(ci)).encode()+b"\0"+ci).hexdigest()}
        run_path=f"/actions/runs/{runid}"; jobpath=run_path+"/attempts/2/jobs?per_page=100"; artifactpath=run_path+"/artifacts?per_page=100"
        data={"/actions/workflows/ci.yml":{"id":workflow_id,"name":R.WORKFLOW_NAME,"path":s.WORKFLOW,"state":"active"},
              run_path:deepcopy(at),run_path+"/attempts/2":deepcopy(at),jobpath:{"total_count":len(jobs),"jobs":jobs},
              artifactpath:{"total_count":1,"artifacts":[deepcopy(artifact)]},"/actions/artifacts/77":deepcopy(artifact),
              "/git/commits/"+expected["candidate_sha"]:{"sha":expected["candidate_sha"],"tree":{"sha":expected["candidate_tree"]}},
              "/git/commits/"+expected["workflow_sha"]:{"sha":expected["workflow_sha"],"parents":[{"sha":"d"*40},{"sha":expected["candidate_sha"]}]},
              "/contents/"+s.WORKFLOW+"?ref="+expected["candidate_sha"]:deepcopy(ci_row),
              "/contents/"+s.WORKFLOW+"?ref="+expected["workflow_sha"]:deepcopy(ci_row)}
        class Client:
            def __init__(self,records,zip_bytes):self.records=records;self.zip_bytes=zip_bytes
            def get_json(self,path):return self.records[path.removeprefix(R.PREFIX)]
            def get_zip(self,artifact_id):assert artifact_id==77;return self.zip_bytes
        result=R.verify_with_client(Client(data,packed),**opts)
        self.assertEqual(result["state"],"SAME_RUN_RECORDS_AND_WITNESS_BYTES_MATCH_ONLY")
        self.assertEqual(result["legacy_parent_suite_equivalence"],"NO_VERIFICADO")
        self.assertTrue(all(result[k] is False for k in s.FALSE_FIELDS))
        for defect in ("attempt","partial_jobs","job_failure","step_skip","artifact_expired","artifact_list","artifact_wrong_run","prior_attempt_artifact","source_drift","merge_parent","zip_digest"):
            bad=deepcopy(data); z=packed
            if defect=="attempt":bad[run_path+"/attempts/2"]["run_attempt"]=1
            if defect=="partial_jobs":bad[jobpath]["total_count"]+=1
            if defect=="job_failure":bad[jobpath]["jobs"][witness_job]["conclusion"]="failure"
            if defect=="step_skip":bad[jobpath]["jobs"][witness_job]["steps"][0]["conclusion"]="skipped"
            if defect=="artifact_expired":bad["/actions/artifacts/77"]["expired"]=True
            if defect=="artifact_list":bad[artifactpath]["total_count"]+=1
            if defect=="artifact_wrong_run":bad["/actions/artifacts/77"]["workflow_run"]["id"]+=1
            if defect=="prior_attempt_artifact":bad["/actions/artifacts/77"]["created_at"]=bad[artifactpath]["artifacts"][0]["created_at"]="2026-12-30T12:10:00Z"
            if defect=="source_drift":bad["/contents/"+s.WORKFLOW+"?ref="+expected["workflow_sha"]]["content"]="Zg=="
            if defect=="merge_parent":bad["/git/commits/"+expected["workflow_sha"]]["parents"][0]["sha"]="e"*40
            if defect=="zip_digest":z=packed[:-1]+b"x"
            with self.subTest(defect=defect),self.assertRaises(R.Hold):R.verify_with_client(Client(bad,z),**opts)
        for members in ({s.WITNESS_FILE:raw,"extra":b"bad"},{"../"+s.WITNESS_FILE:raw}):
            badzip=io.BytesIO()
            with zipfile.ZipFile(badzip,"w") as archive:
                for n,v in members.items():archive.writestr(n,v)
            with self.assertRaises(ValueError):R.artifact_member(badzip.getvalue())

    def test_actual_current_aggregate_shell_requires_every_exact_context_and_selector(self):
        # Execute the actual workflow shell, not a reimplemented model. Its
        # predecessor test intentionally lacked the additive V3 selector
        # outputs; preserve all old denial cases plus new selector custody.
        raw=(ROOT/s.WORKFLOW).read_bytes()
        current=g._ancestor_boundary_v3_yaml_bytes(raw)
        command=current["jobs"]["application"]["steps"][0]["run"]
        good={"INFRA_RESULT":"success","PRODUCT_RESULT":"success","CONTROL_RESULT":"success",
              "PRODUCT_SCOPE":"APPLICATION","CONTROL_SCOPE":"APPLICATION",
              "EXPECTED_SHA":"a"*40,"PRODUCT_SHA":"a"*40,"CONTROL_SHA":"a"*40,
              "PRODUCT_TREE":"b"*40,"CONTROL_TREE":"b"*40,
              "V3_SELECTOR_RESULT":"success","V3_SELECTOR_SHA":"a"*40,"V3_SELECTOR_TREE":"b"*40,
              "V3_SELECTOR_WITNESS_SHA256":"c"*64,"V3_SELECTOR_ARTIFACT_ID":"123",
              "V3_SELECTOR_ARTIFACT_DIGEST":"d"*64}
        cases=[({},True),({"PRODUCT_SCOPE":"CONTROL_PLANE_ONLY","CONTROL_SCOPE":"CONTROL_PLANE_ONLY"},True)]
        cases += [({key:value},False) for key in ("INFRA_RESULT","PRODUCT_RESULT","CONTROL_RESULT","V3_SELECTOR_RESULT")
                  for value in ("failure","cancelled","skipped","")]
        cases += [({key:value},False) for key,value in (
            ("PRODUCT_SCOPE",""),("CONTROL_SCOPE","CONTROL_PLANE_ONLY"),("EXPECTED_SHA",""),
            ("PRODUCT_SHA","c"*40),("CONTROL_SHA","c"*40),("PRODUCT_TREE",""),("CONTROL_TREE","c"*40),
            ("V3_SELECTOR_SHA","c"*40),("V3_SELECTOR_TREE","c"*40),("V3_SELECTOR_WITNESS_SHA256",""),
            ("V3_SELECTOR_WITNESS_SHA256","z"*64),("V3_SELECTOR_ARTIFACT_ID","0"),("V3_SELECTOR_ARTIFACT_ID","01"),
            ("V3_SELECTOR_ARTIFACT_ID","-7"),("V3_SELECTOR_ARTIFACT_DIGEST","f"*63),("V3_SELECTOR_ARTIFACT_DIGEST","x"*64),
        )]
        with tempfile.TemporaryDirectory() as td:
            summary=Path(td)/"summary"
            for changes,expected in cases:
                with self.subTest(changed=tuple(changes),expected=expected):
                    summary.unlink(missing_ok=True)
                    env={"PATH":os.defpath,"GITHUB_STEP_SUMMARY":str(summary),**good,**changes}
                    result=subprocess.run(["bash","-c",command],env=env,capture_output=True,timeout=10)
                    self.assertEqual(result.returncode==0,expected)
                    self.assertEqual(summary.is_file(),expected)
                    if expected:self.assertEqual(summary.read_text(),"SOURCE_REGRESSION_QUORUM=GREEN|release=NO_VERIFICADO|runtime=NO_VERIFICADO\n")
            for key in good:
                with self.subTest(missing=key):
                    summary.unlink(missing_ok=True)
                    env={"PATH":os.defpath,"GITHUB_STEP_SUMMARY":str(summary),**good};del env[key]
                    result=subprocess.run(["bash","-c",command],env=env,capture_output=True,timeout=10)
                    self.assertNotEqual(result.returncode,0);self.assertFalse(summary.exists())

    def test_current_catalog_and_legacy_projection_both_fail_closed(self):
        # Both actual-source contracts remain live: candidate and immutable
        # predecessor graph. No historical row is rewritten to claim 23.
        observed=g.verify(ROOT)
        self.assertEqual(observed["catalog_size"],23)
        self.assertTrue(observed["ancestor_boundary_v3_source_custody"])
        for key in ("automatic_go","release_admission","ancestor_boundary_v3_selector_admitted"):
            self.assertIs(observed[key],False)
        self.assertEqual(observed["runtime"],"NO_VERIFICADO")
        raw=(ROOT/s.WORKFLOW).read_bytes();old=s.project_previous_ci_bytes(raw)
        previous=g._ancestor_boundary_v3_yaml_bytes(old)
        g._control_custody_observation_contract(previous)
        g._inspect_jobs("CI_OFFHOST",previous,compact=True)
        manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
        actual={p.name for p in (ROOT/g.WORKFLOWS).iterdir() if p.suffix.lower() in {".yml",".yaml"}}
        hist,names,has_v3=g._ancestor_boundary_v3_projection(ROOT,manifest,actual,managed=True)
        self.assertTrue(has_v3);self.assertEqual(len(names),22)
        self.assertTrue(a.FILENAME in actual and a.FILENAME not in names)
        self.assertEqual(hist,g.ancestor_boundary_v3_previous_manifest(manifest))
        for defect in ("drop_actor_row","drop_custody_row","drop_actor_workflow","predecessor_row_drift"):
            changed=deepcopy(manifest);untrusted=set(actual)
            if defect=="drop_actor_row":del changed[a.REVISION]
            if defect=="drop_custody_row":del changed[C.REVISION]
            if defect=="drop_actor_workflow":untrusted.remove(a.FILENAME)
            if defect=="predecessor_row_drift":changed[a.PREVIOUS_CUSTODY_REVISION]["automatic_go"]=True
            with self.subTest(defect=defect),self.assertRaises(g.WorkflowAuthorityRed):
                g._ancestor_boundary_v3_projection(ROOT,changed,untrusted,managed=True)

    def test_exact_prior_receipt_job_offhost_token_step_and_no_aggregate_authority(self):
        from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as P
        import ast
        proposed=g._yaml(ROOT/s.WORKFLOW);base=s.project_previous_ci(proposed)
        job=proposed["jobs"][P.JOB]
        self.assertEqual(job,P.job())
        self.assertEqual(job["permissions"],{"contents":"read","actions":"read"})
        self.assertEqual(job["if"],D.PULL_ONLY_IF)
        self.assertNotIn("outputs",job);self.assertNotIn("environment",job)
        self.assertNotIn(P.JOB,proposed["jobs"]["application"]["needs"])
        self.assertEqual(job["steps"][0]["with"]["ref"],P.PRIOR["candidate_sha"])
        self.assertEqual(job["steps"][1]["with"]["ref"],a.BASE_SOURCE)
        self.assertFalse(job["steps"][0]["with"]["persist-credentials"])
        self.assertFalse(job["steps"][1]["with"]["persist-credentials"])
        self.assertEqual(job["steps"][2]["with"]["ref"],P.REVIEWED_SHA)
        self.assertFalse(job["steps"][2]["with"]["persist-credentials"])
        self.assertEqual(job["steps"][2]["with"]["path"],P.REVIEWED)
        self.assertEqual([step["env"] for step in job["steps"] if "env" in step],
                         [{P.TOKEN:"${{ github.token }}"}])
        self.assertEqual(job["steps"][5]["working-directory"],P.SOURCE)
        self.assertIn("os.environ.pop(TOKEN",P.PROGRAM)
        self.assertIn("verified.verify_official_readonly(token",P.PROGRAM)
        self.assertIn("prior_live_event=event",P.PROGRAM)
        self.assertIn('observe("/actions/artifacts/"+str(listed["id"]))',P.PROGRAM)
        self.assertNotIn("secrets.",P.PROGRAM)
        ast.parse(P.PROGRAM)
        for step in job["steps"]:
            if "run" in step:self.assertEqual(subprocess.run(["bash","-n","-c",step["run"]],capture_output=True).returncode,0)
        for defect in ("ref","reviewed_ref","reviewed_credentials","reviewed_hash","event_path","credentials","token_scope","rights","aggregate","prior_id","skip"):
            bad=deepcopy(proposed);j=bad["jobs"][P.JOB]
            if defect=="ref":j["steps"][0]["with"]["ref"]="main"
            if defect=="reviewed_ref":j["steps"][2]["with"]["ref"]="main"
            if defect=="reviewed_credentials":j["steps"][2]["with"]["persist-credentials"]=True
            if defect=="reviewed_hash":j["steps"][5]["run"]=j["steps"][5]["run"].replace(P.REVIEWED_MODULE_SHA256,"0"*64)
            if defect=="event_path":j["steps"][5]["run"]=j["steps"][5]["run"].replace("_github_workflow/event.json","candidate/event.json")
            if defect=="credentials":j["steps"][0]["with"]["persist-credentials"]=True
            if defect=="token_scope":j["env"][P.TOKEN]="${{ github.token }}"
            if defect=="rights":j["permissions"]["actions"]="write"
            if defect=="aggregate":bad["jobs"]["application"]["needs"].append(P.JOB)
            if defect=="prior_id":j["steps"][5]["run"]=j["steps"][5]["run"].replace(str(P.PRIOR["run_id"]),"1")
            if defect=="skip":j["continue-on-error"]=True
            with self.subTest(defect=defect),self.assertRaises(ValueError):s.project_previous_ci(bad)
            with self.assertRaises(ValueError):s.verify_ci_extension(base,bad)

    def test_prior_receipt_program_pin_checks_without_network_or_authority(self):
        from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as P
        from unittest.mock import patch
        from contextlib import redirect_stderr
        scope={"__name__":"prior_receipt_test_only"};exec(compile(P.PROGRAM,"<receipt-program>","exec"),scope)
        roles={role:{**{k:v for k,v in P.PRIOR_ARTIFACTS[role].items() if k!="size"},**DR.FALSE,
                      "same_full_node_set":True,"current_missing_declarations":[],"immutable_missing_declarations":[],
                      "immutable_failed_or_skipped":[]} for role in ("product","control")}
        result={"state":"OFFICIAL_DIAGNOSTIC_EVIDENCE_MATCH_ONLY","remote_authentication":"PINNED_GITHUB_READONLY_REST_TRANSPORT",
                "run_conclusion":"failure","run_id":P.PRIOR["run_id"],"run_attempt":1,
                "candidate_sha":P.PRIOR["candidate_sha"],"candidate_tree":P.PRIOR["candidate_tree"],"workflow_sha":P.PRIOR["workflow_sha"],
                "roles":roles,**DR.FALSE}
        event_pair=("a"*40,"b"*40)
        result["prior_pull_binding"]={"kind":"RUNNER_EVENT_PAIR","pull_id":P.PRIOR_PULL_ID,"pull_number":P.PRIOR["pull_number"],
                                      "historical_base_sha":P.PRIOR_BASE_SHA,"event_head_sha":event_pair[0],"event_base_sha":event_pair[1]}
        # This is a fabricated *unit fixture*, not authentication or a receipt.
        self.assertEqual(scope["verify_role_pins"](result,event_pair),result)
        for defect in ("new_run","success","artifact","member","authority","missing","immutable_red","binding_missing","event_head","pull_id","historic_base"):
            bad=deepcopy(result)
            if defect=="new_run":bad["run_id"]+=1
            if defect=="success":bad["run_conclusion"]="success"
            if defect=="artifact":bad["roles"]["product"]["artifact_id"]+=1
            if defect=="member":bad["roles"]["control"]["member_sha256"]="f"*64
            if defect=="authority":bad["roles"]["control"]["automatic_go"]=True
            if defect=="missing":bad["roles"]["product"]["current_missing_declarations"]=["test"]
            if defect=="immutable_red":bad["roles"]["product"]["immutable_failed_or_skipped"]=[{}]
            if defect=="binding_missing":bad.pop("prior_pull_binding")
            if defect=="event_head":bad["prior_pull_binding"]["event_head_sha"]="c"*40
            if defect=="pull_id":bad["prior_pull_binding"]["pull_id"]+=1
            if defect=="historic_base":bad["prior_pull_binding"]["historical_base_sha"]="c"*40
            with self.subTest(defect=defect),self.assertRaises(ValueError):scope["verify_role_pins"](bad,event_pair)
        err=io.StringIO()
        with patch.dict(os.environ,{P.TOKEN:"SYNTHETIC_UNIT_TEST_TOKEN","GITHUB_ACTIONS":"false"},clear=True),redirect_stderr(err):
            self.assertEqual(scope["main"](),2)
            self.assertNotIn(P.TOKEN,os.environ)
        self.assertEqual(err.getvalue(),"V3_PRIOR_OFFICIAL_RECEIPT=HOLD|stage=CONTEXT\n")

    def test_prior_receipt_reviewed_source_and_runner_event_custody(self):
        from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as P
        scope={"__name__":"prior_receipt_custody_test"};exec(compile(P.PROGRAM,"<receipt-program>","exec"),scope)
        with tempfile.TemporaryDirectory() as td:
            temp=Path(td);root=temp/"reviewed";root.mkdir()
            source=root/P.REVIEWED_MODULE;source.parent.mkdir()
            original=(ROOT/P.REVIEWED_MODULE).read_bytes()
            source.write_bytes(original)
            with patch.object(scope["selector"],"checkout_identity",return_value=(P.REVIEWED_SHA,P.REVIEWED_TREE)):
                self.assertEqual(scope["reviewed_bytes"](root),original)
                source.write_bytes(original+b"\n")
                with self.assertRaises(ValueError):scope["reviewed_bytes"](root)
                with self.assertRaises(ValueError):scope["reviewed_module"](b"raise RuntimeError('must not execute')",ROOT)
            with patch.object(scope["selector"],"checkout_identity",return_value=("a"*40,P.REVIEWED_TREE)):
                with self.assertRaises(scope["ReviewedHold"]) as blocked:scope["reviewed_bytes"](root)
                self.assertEqual(blocked.exception.reason,"CHECKOUT_IDENTITY")
            with patch.object(scope["selector"],"checkout_identity",return_value=(P.REVIEWED_SHA,P.REVIEWED_TREE)):
                with self.assertRaises(scope["ReviewedHold"]) as blocked:scope["reviewed_bytes"](root)
                self.assertEqual(blocked.exception.reason,"SOURCE_DIGEST")
            with self.assertRaises(scope["ReviewedHold"]) as blocked:
                scope["reviewed_check"]("SOURCE_READ",lambda:(_ for _ in ()).throw(ValueError("SECRET_TEST_SENTINEL")))
            self.assertEqual(blocked.exception.reason,"SOURCE_READ")
            self.assertNotIn("SECRET_TEST_SENTINEL",str(blocked.exception))
            runner=temp/"runner";runner.mkdir();parent=runner/"_github_workflow";parent.mkdir()
            event=parent/"event.json";event.write_bytes(b'{"number":1499}');event.chmod(0o600)
            env={"RUNNER_TEMP":str(runner),"GITHUB_EVENT_PATH":str(event)}
            with patch.dict(os.environ,env,clear=True):
                self.assertEqual(scope["event_bytes"](),b'{"number":1499}')
                read=scope["catalog"]._source_bytes
                def after_read(*args):
                    out=read(*args);event.chmod(0o640);return out
                with patch.object(scope["catalog"],"_source_bytes",side_effect=after_read),self.assertRaises(ValueError):
                    scope["event_bytes"]()
                event.chmod(0o600)
                event.chmod(0o666)
                with self.assertRaises(ValueError):scope["event_bytes"]()
                event.chmod(0o600);other=runner/"other.json";other.write_bytes(b"{}")
                with patch.dict(os.environ,{"GITHUB_EVENT_PATH":str(other)}),self.assertRaises(ValueError):
                    scope["event_bytes"]()
                event.unlink();event.symlink_to(other)
                with self.assertRaises(ValueError):scope["event_bytes"]()

    def test_prior_receipt_duplicate_historical_namespace_and_foreign_denial(self):
        from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as P
        import scripts
        scope={"__name__":"prior_receipt_namespace_test"};exec(compile(P.PROGRAM,"<receipt-program>","exec"),scope)
        raw=(ROOT/P.REVIEWED_MODULE).read_bytes()
        root=(ROOT/"scripts").resolve(strict=True)
        with patch.object(scripts,"__path__",[str(root),str(root)]):
            verified=scope["reviewed_module"](raw,ROOT)
            self.assertEqual(verified.PRIOR_EXACT["run_id"],P.PRIOR["run_id"])
        with tempfile.TemporaryDirectory() as td:
            for paths in ([],[str(root),td],[td]):
                with self.subTest(paths_count=len(paths)),patch.object(scripts,"__path__",paths):
                    with self.assertRaises(scope["ReviewedHold"]) as blocked:scope["reviewed_module"](raw,ROOT)
                    self.assertEqual(blocked.exception.reason,"NAMESPACE")
        with self.assertRaises(scope["ReviewedHold"]) as blocked:
            scope["reviewed_module"](raw+b"\n",ROOT)
        self.assertEqual(blocked.exception.reason,"RAW_DIGEST")

    def test_prior_receipt_context_can_reach_checkout_without_host_credentials(self):
        from scripts import rc6_ancestor_boundary_prior_receipt_job_v3 as P
        from contextlib import redirect_stderr
        scope={"__name__":"prior_receipt_context_test"};exec(compile(P.PROGRAM,"<receipt-program>","exec"),scope)
        env={P.TOKEN:"SYNTHETIC_UNIT_TEST_TOKEN","GITHUB_ACTIONS":"true",
             "RUNNER_ENVIRONMENT":"github-hosted","GITHUB_REPOSITORY":P.PRIOR["repository"],
             "GITHUB_EVENT_NAME":"pull_request","GITHUB_REPOSITORY_ID":str(P.PRIOR["repository_id"]),
             "GITHUB_JOB":P.JOB,"GITHUB_HEAD_REF":P.PRIOR["head_branch"],"GITHUB_BASE_REF":"main",
             "GITHUB_REF":"refs/pull/1499/merge","GITHUB_RUN_ATTEMPT":"1",
             "GITHUB_RUN_ID":str(P.PRIOR["run_id"]+1),"GITHUB_WORKSPACE":"/synthetic-workspace"}
        # Deliberately stop at the first checkout operation. This validates
        # only real inline-program CONTEXT and token removal, not REST or GO.
        def stop(path):
            self.assertEqual(path,env["GITHUB_WORKSPACE"])
            self.assertNotIn(P.TOKEN,os.environ)
            raise RuntimeError("STOP_BEFORE_CHECKOUT")
        err=io.StringIO()
        with patch.dict(os.environ,env,clear=True),patch.object(scope["selector"],"_exact_dir",side_effect=stop) as checkout,redirect_stderr(err):
            self.assertEqual(scope["main"](),2)
            checkout.assert_called_once_with(env["GITHUB_WORKSPACE"])
        self.assertEqual(err.getvalue(),"V3_PRIOR_OFFICIAL_RECEIPT=HOLD|stage=EXACT_CHECKOUTS\n")
        # The exact reviewed alias list belongs to selector, not actor.
        # Exercise every existing alias and both ambient token alternatives.
        for key in scope["selector"].HOST_ALIASES+("GH_TOKEN","GITHUB_TOKEN"):
            err=io.StringIO()
            with self.subTest(key=key),patch.dict(os.environ,{**env,key:"SYNTHETIC_FORBIDDEN"},clear=True),patch.object(scope["selector"],"_exact_dir",side_effect=stop) as checkout,redirect_stderr(err):
                self.assertEqual(scope["main"](),2)
                self.assertNotIn(P.TOKEN,os.environ);checkout.assert_not_called()
            self.assertEqual(err.getvalue(),"V3_PRIOR_OFFICIAL_RECEIPT=HOLD|stage=CONTEXT\n")

    def test_additive_exact_workflow_no_old_job_mutation(self):
        raw=(ROOT/s.WORKFLOW).read_bytes();proposed=g._yaml(ROOT/s.WORKFLOW);base=s.project_previous_ci(proposed)
        self.assertEqual(__import__("hashlib").sha256(s.project_previous_ci_bytes(raw)).hexdigest(),s.PREVIOUS_CI_SHA256)
        with self.assertRaises(s.Hold):s.project_previous_ci_bytes(raw.replace(b"test \"$PRODUCT_RESULT\" = success", b"true",1))
        from scripts import rc6_a14_ci_workflow_transition as a14
        historical=a14.project_semantic(proposed) if a14.semantic(proposed)==a14.NEW_SEM else proposed
        self.assertEqual(s.extend_ci_workflow(base),historical)
        self.assertEqual(s.verify_ci_extension(base,proposed)["state"],"ADDITIVE_CI_WITNESS_SOURCE_MATCH_ONLY")
        for name,job in base["jobs"].items():
            if name!="application":self.assertEqual(historical["jobs"][name],job)
        job=proposed["jobs"][s.JOB];self.assertEqual(job["permissions"],{"contents":"read"});self.assertNotIn("environment",job)
        self.assertEqual(job["steps"][1]["with"]["ref"],a.BASE_SOURCE);self.assertFalse(job["steps"][1]["with"]["persist-credentials"])
        self.assertEqual(proposed["jobs"]["application"]["needs"],base["jobs"]["application"]["needs"]+[s.JOB])
        for defect in ("remove_old_job","skip","wrong_old_ref","old_job_change","drop_aggregate","add_permission","extra_current_env"):
            bad=deepcopy(proposed)
            if defect=="remove_old_job":del bad["jobs"]["product-source"]
            if defect=="skip":bad["jobs"][s.JOB]["continue-on-error"]=True
            if defect=="wrong_old_ref":bad["jobs"][s.JOB]["steps"][1]["with"]["ref"]="a"*40
            if defect=="old_job_change":bad["jobs"]["control-source"]["timeout-minutes"]+=1
            if defect=="drop_aggregate":bad["jobs"]["application"]["needs"].remove(s.JOB)
            if defect=="add_permission":bad["jobs"][s.JOB]["permissions"]["actions"]="write"
            if defect=="extra_current_env":bad["jobs"][s.JOB]["env"]["GITHUB_TOKEN"]="SYNTHETIC"
            with self.subTest(defect=defect),self.assertRaises(s.Hold):s.verify_ci_extension(base,bad)
            with self.assertRaises(s.Hold):s.project_previous_ci(bad)


DIAGNOSTIC_BASE='tests/test_rc6_workflow_authority_guard.py::TestWorkflowAuthorityGuard::test_fixture'
NODES=[DIAGNOSTIC_BASE+'[private-parameter-one]',DIAGNOSTIC_BASE+'[private-parameter-two]']
DECLARED={DIAGNOSTIC_BASE:'a'*64}


def diagnostic_report(nodes):
    return dict(collected=list(nodes),selected=list(nodes),phases=[[n,p,'passed',False] for n in nodes for p in ('setup','call','teardown')],deselected=0,collect_errors=0,logs=[],exit_code=0)


class DiagnosticTests(unittest.TestCase):
    def test_diagnostic_red_safe_full_hash_and_immutable_pass(self):
        current=diagnostic_report(NODES);current['phases'][1][2]='failed';current['logs']=[list(current['phases'][1])];current['exit_code']=1
        out=DIAG.diagnostic_summary('product',{'current':NODES,'immutable':NODES},dict(current=current,immutable=diagnostic_report(NODES)),DECLARED)
        self.assertEqual(out['state'],'SOURCE_ONLY_DIAGNOSTIC_HOLD');self.assertTrue(out['same_full_node_set'])
        self.assertEqual(out['current']['state'],'OBSERVED_RED');self.assertEqual(out['immutable']['state'],'OBSERVED_ALL_PHASES_PASS')
        self.assertEqual(out['current']['failed_or_skipped'],[dict(base=DIAGNOSTIC_BASE,node_sha256=Q.digest(NODES[0]),phase='call',outcome='failed',xfail=False)])
        self.assertNotIn('private-parameter',json.dumps(out));self.assertTrue(all(out[k] is False for k in DIAG.routes.FALSE))

    def test_parameterized_collection_mismatch_digest_only(self):
        current=NODES[:1];old=NODES[1:]
        out=DIAG.diagnostic_summary('control',{'current':current,'immutable':old},dict(current=diagnostic_report(current),immutable=diagnostic_report(old)),DECLARED)
        self.assertFalse(out['same_full_node_set']);self.assertEqual(out['current_only'][0]['node_sha256'],Q.digest(current[0]))
        self.assertNotIn('private-parameter',json.dumps(out))

    def test_invalid_phase_node_and_deselection_fail_closed(self):
        for defect in ('missing','dup','unexpected','collection','deselect','exit2','unknown_log','unknown_declaration','fake_exit1'):
            r=diagnostic_report(NODES);declared=DECLARED
            if defect=='missing':r['phases'].pop()
            if defect=='dup':r['phases'][0]=r['phases'][1]
            if defect=='unexpected':r['phases'][0][0]=DIAGNOSTIC_BASE+'[foreign]'
            if defect=='collection':r['selected'].pop()
            if defect=='deselect':r['deselected']=1
            if defect=='exit2':r['exit_code']=2
            if defect=='unknown_log':r['logs']=[[DIAGNOSTIC_BASE+'[foreign]','call','failed',False]]
            if defect=='unknown_declaration':r['phases'][1][2]='failed';declared={}
            if defect=='fake_exit1':r['exit_code']=1
            with self.subTest(defect=defect),self.assertRaises(ValueError):DIAG.reduce_execution(r,NODES,declared)

    def test_setup_failure_and_subtest_failures_are_observed_not_green(self):
        r=diagnostic_report(NODES);r['phases'][0][2]='failed';r['phases'].pop(1);r['logs']=[[NODES[1],'call','failed',False]];r['exit_code']=1
        value=DIAG.reduce_execution(r,NODES,DECLARED)
        self.assertEqual(value['state'],'OBSERVED_RED');self.assertEqual(len(value['failed_or_skipped']),2)
        self.assertTrue(value['failed_or_skipped'][1]['additional_log'])

    def test_diagnostic_producer_rejects_push_and_retry_before_checkout(self):
        params=dict(current=None,immutable=None,historical_main=None,source='a'*40,tree='b'*40,
                    workflow_sha='c'*40,job=D.PRODUCT,run_id=1)
        for event,attempt in (('push',1),('pull_request',2)):
            with self.subTest(event=event,attempt=attempt),self.assertRaises(DIAG.Hold):
                DIAG.run_diagnostic('product',**params,event=event,attempt=attempt)

    def test_diagnostic_shallow_clone_fetches_exact_legacy_before_checkout(self):
        # Reproduce the hosted failure using only local synthetic Git commits.
        # The fixed copy must retain no-hardlink/no-remotes/tree cleanliness
        # checks. The unchanged canonical body serves as the negative control.
        def git(where,*args):
            return subprocess.run(['git','-C',str(where),*args],check=True,
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True).stdout.strip()
        def copy_function(run):
            start=run.index('copy_candidate() {')
            end=run.index('\n}',start)+2
            return run[start:end]
        old=s.project_previous_ci(g._yaml(ROOT/s.WORKFLOW))
        original=copy_function(old['jobs']['product-source']['steps'][3]['run'])
        fixed=copy_function(D.diagnostic_jobs(old)[D.PRODUCT]['steps'][3]['run'])
        self.assertNotEqual(original,fixed)
        with tempfile.TemporaryDirectory() as td:
            td=Path(td);full=td/'full';full.mkdir();git(full,'init','-q')
            git(full,'config','user.name','Synthetic Fixture');git(full,'config','user.email','synthetic@example.invalid')
            (full/'sample.txt').write_text('legacy\n');git(full,'add','sample.txt');git(full,'commit','-qm','legacy')
            legacy=git(full,'rev-parse','HEAD');tree=git(full,'rev-parse','HEAD^{tree}')
            (full/'sample.txt').write_text('candidate\n');git(full,'commit','-qam','candidate')
            source=td/'shallow';git(td,'clone','-q','--depth=1','--no-tags',full.as_uri(),str(source))
            git(source,'fetch','--no-tags','--depth=1','--',full.as_uri(),legacy)
            self.assertEqual(git(source,'cat-file','-t',legacy),'commit')
            scratch=td/'scratch';scratch.mkdir();(scratch/'home').mkdir()
            def run(function,target):
                cmd='set -Eeuo pipefail; umask 077; scratch="$1"\n'+function+'\ncopy_candidate "$2" "$3" "$4" "$5" "$4"'
                return subprocess.run(['bash','-c',cmd,'bash',str(scratch),str(source),str(target),legacy,tree],
                    capture_output=True,text=True)
            red=run(original,td/'red');self.assertNotEqual(red.returncode,0)
            self.assertIn('unable to read tree',red.stderr)
            target=td/'green';green=run(fixed,target);self.assertEqual(green.returncode,0,green.stderr)
            self.assertEqual(git(target,'rev-parse','HEAD'),legacy)
            self.assertEqual(git(target,'rev-parse','HEAD^{tree}'),tree)
            self.assertEqual(git(target,'remote'),'')
            self.assertEqual(git(target,'status','--porcelain','--untracked-files=all'),'')
            self.assertEqual((target/'sample.txt').read_text(),'legacy\n')
            self.assertNotEqual(run(fixed,target).returncode,0)

    def test_parent_collection_long_identity_geometry_does_not_relax_legacy(self):
        # Use exact real pytest collection and canonical nodeid validator.
        # The 4096-character limit belongs to legacy declaration nodes, not
        # unrelated parent tests which may have long printable parameter IDs.
        with tempfile.TemporaryDirectory() as td:
            td=Path(td);root=td/"root";root.mkdir()
            synthetic=root/"test_parent.py"
            synthetic.write_text("import pytest\n@pytest.mark.parametrize('value',[1],ids=['"+("x"*5000)+"'])\ndef test_parent(value): assert value==1\n")
            env={**os.environ,"PYTEST_DISABLE_PLUGIN_AUTOLOAD":"1"}
            env.pop("PYTEST_ADDOPTS",None);env.pop("PYTEST_PLUGINS",None)
            report=DIAG.plugin_run(root,["-p","no:cacheprovider","--collect-only","-q","test_parent.py"],env,td/"collection",collect_only=True)
            nodes=report["selected"];self.assertEqual(nodes,report["collected"])
            self.assertEqual(ROUTES.parent_ids(nodes),set(nodes))
            self.assertEqual(ROUTES.parent_geometry(nodes)["over_legacy_char_limit"],1)
            with self.assertRaises(ROUTES.RouteHold):ROUTES.ids(nodes)
            with self.assertRaises(ValueError):Q.declaration_id(nodes[0])
            for bad,reason in ((nodes+nodes,"NODEID_DUPLICATE"),(["a\n"],"NODEID_NONPRINTABLE"),
                               (["x"*65536],"NODEID_CHAR_LENGTH")):
                with self.subTest(reason=reason),self.assertRaises(DIAG.Hold) as error:
                    DIAG.component("PRODUCT_NODE_ACCOUNTING",ROUTES.parent_ids,bad)
                self.assertEqual(DIAG.safe_reason(error.exception),"PARENT_"+reason)
            with self.assertRaises(ROUTES.RouteHold):ROUTES.parent_ids([])
            # Parent layout accepts an unrelated printable item with no
            # declaration separator but cannot classify it as legacy.
            self.assertEqual(ROUTES.parent_geometry(["unrelated"])["no_legacy_separator"],1)
            with self.assertRaises(ROUTES.RouteHold):ROUTES.ids(["unrelated"])

    def test_control_parent_long_nodes_are_identity_only_bounded_by_private_report(self):
        with tempfile.TemporaryDirectory() as td:
            td=Path(td);root=td/"root";root.mkdir()
            (root/"test_parent.py").write_text("import pytest\n@pytest.mark.parametrize('value',[1],ids=['"+("x"*70000)+"'])\ndef test_parent(value): assert value==1\n")
            env={**os.environ,"PYTEST_DISABLE_PLUGIN_AUTOLOAD":"1"}
            env.pop("PYTEST_ADDOPTS",None);env.pop("PYTEST_PLUGINS",None)
            report=DIAG.plugin_run(root,["-p","no:cacheprovider","--collect-only","-q","test_parent.py"],env,td/"collection",collect_only=True)
            nodes=report["selected"];self.assertEqual(nodes,report["collected"])
            self.assertEqual(ROUTES.parent_ids(nodes,route="control"),set(nodes))
            self.assertGreater(ROUTES.parent_geometry(nodes,route="control")["max_node_chars"],65535)
            with self.assertRaises(ROUTES.RouteHold):ROUTES.parent_ids(nodes,route="product")
            with self.assertRaises(ROUTES.RouteHold):ROUTES.ids(nodes)
            for bad,reason in ((nodes+nodes,"NODEID_DUPLICATE"),(["a\n"],"NODEID_NONPRINTABLE"),
                               (["x\u202e"],"NODEID_NONPRINTABLE"),(["x\ud800"],"NODEID_UTF8_ENCODING")):
                with self.subTest(reason=reason),self.assertRaises(DIAG.Hold) as error:
                    DIAG.component("CONTROL_NODE_ACCOUNTING",ROUTES.parent_ids,bad,route="control")
                self.assertEqual(DIAG.safe_reason(error.exception),"PARENT_"+reason)
            from unittest.mock import patch
            with patch.object(ROUTES,"CONTROL_REPORT_MAX_BYTES",10):
                with self.assertRaises(ROUTES.RouteHold):ROUTES.parent_ids(["abcdef","ghijkl"],route="control")
            self.assertEqual(DIAG.MAX_PRIVATE,ROUTES.CONTROL_REPORT_MAX_BYTES)
            self.assertEqual(DIAG.PROFILE_PINS[C.DUAL_PLAN],"743c244c10f77a845537f61a9e411684284d8ad7")
            self.assertNotEqual(DIAG.CURRENT_PLAN_BLOB,DIAG.PROFILE_PINS[C.DUAL_PLAN])
            self.assertEqual(DIAG.profile_pins_digest(),Q.digest({"immutable":DIAG.PROFILE_PINS,
                "current":{**DIAG.PROFILE_PINS,C.DUAL_PLAN:DIAG.CURRENT_PLAN_BLOB}}))
            self.assertEqual(DIAG.safe_reason(ValueError("DUAL_SUITE_PLAN_MISMATCH")),"DUAL_SUITE_PLAN_MISMATCH")

    def test_real_pytest_native_subtests_keep_exact_parent_phases_and_red_logs(self):
        # Real pinned pytest, not a synthetic dict: makereport fires for each
        # native unittest subtest. A parent must still have exactly three
        # phases; non-pass subtest output cannot be discarded.
        import pytest
        self.assertEqual(pytest.__version__,"9.1.1")
        with tempfile.TemporaryDirectory() as td:
            td=Path(td);root=td/"root";root.mkdir();(root/"tests").mkdir()
            p=root/"tests/test_subtests.py"
            for label,body in (("green","self.assertGreater(case,-1)"),
                               ("red","self.assertEqual(case,0)"),
                               ("skip","self.skipTest('synthetic skip')")):
                p.write_text("import unittest\nclass TestNested(unittest.TestCase):\n"
                    "    def test_nested(self):\n        for case in range(3):\n"
                    "            with self.subTest(case=case): "+body+"\n")
                env={**os.environ,"PYTEST_DISABLE_PLUGIN_AUTOLOAD":"1"}
                env.pop("PYTEST_ADDOPTS",None);env.pop("PYTEST_PLUGINS",None)
                diag=DIAG.plugin_run(root,["-p","no:cacheprovider","-q","tests/test_subtests.py"],env,td/("d-"+label))
                self.assertEqual(diag["selected"],diag["collected"])
                self.assertEqual([r[1] for r in diag["phases"]],["setup","call","teardown"])
                base="tests/test_subtests.py::TestNested::test_nested"
                decl={base: {}}
                result=DIAG.reduce_execution(diag,diag["selected"],decl)
                self.assertEqual(result["state"],"OBSERVED_ALL_PHASES_PASS" if label=="green" else "OBSERVED_RED")
                if label=="green":self.assertEqual(diag["logs"],[])
                else:self.assertTrue(diag["logs"])
                work=td/("s-"+label);work.mkdir()
                plugin=work/"private_accounting.py";plugin.write_text(s.PLUGIN)
                report=work/"report.json";env.update(PYTHONPATH=str(work),RC6_V3_ACCOUNTING_REPORT=str(report))
                run=subprocess.run([sys.executable,"-B","-m","pytest","-p","no:cacheprovider","-p","private_accounting","-q","tests/test_subtests.py"],
                    cwd=root,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
                value=s._private_report(report)
                self.assertEqual(value["exit_code"],run.returncode)
                self.assertEqual([r[1] for r in value["phases"]],["setup","call","teardown"])
                if label=="green":self.assertEqual((value["log_failures"],run.returncode),(0,0))
                else:self.assertGreater(value["log_failures"],0)

    def test_route_and_selector_hold_markers_are_finite_and_red(self):
        secret='example-sensitive-parameter: do not expose'
        def fail(exc):
            raise exc
        for err,reason in ((DIAG.Hold('V3_ROUTE_DIAGNOSTIC_COLLECT_RED'),'COLLECT_RED'),
                           (ValueError('CI_CONTROL_SCOPE_INVENTORY_UNVERIFIED'),'CI_CONTROL_SCOPE_INVENTORY_UNVERIFIED'),
                           (OSError(secret),'UNEXPECTED'),(DIAG.Hold(secret),'UNEXPECTED')):
            with self.assertRaises(DIAG.StageHold) as caught:
                DIAG.phase('CURRENT_COLLECTION',fail,err)
            marker=DIAG.hold_marker(caught.exception)
            self.assertEqual(marker,'V3_ROUTE_DIAGNOSTIC_HOLD|stage=CURRENT_COLLECTION|reason='+reason)
            self.assertNotIn(secret,marker)
        self.assertEqual(DIAG.hold_marker(DIAG.StageHold(secret,secret)),
                         'V3_ROUTE_DIAGNOSTIC_HOLD|stage=ENTRY|reason=UNEXPECTED')
        self.assertEqual(s.hold_marker(s.PartitionHold([('historical','PYTEST_COLLECTION_RED'),('current','PHASE_RED')])),
                         'V3_CI_SELECTOR_HOLD|stage=PARTITION|historical=PYTEST_COLLECTION_RED|current=PHASE_RED')
        self.assertEqual(s.hold_marker(s.PartitionHold([('historical',secret)])),
                         'V3_CI_SELECTOR_HOLD|stage=RUNNER|reason=UNEXPECTED')
        self.assertEqual(s.hold_marker(ValueError(secret)),
                         'V3_CI_SELECTOR_HOLD|stage=RUNNER|reason=UNEXPECTED')

        with self.assertRaises(DIAG.Hold) as component_error:
            DIAG.component("CONTROL_NODE_ACCOUNTING",fail,RuntimeError(secret))
        self.assertEqual(DIAG.safe_reason(component_error.exception),"CONTROL_NODE_ACCOUNTING")
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            with patch.object(DIAG.subprocess,"run",return_value=subprocess.CompletedProcess([],4)):
                with self.assertRaises(DIAG.Hold) as missing:
                    DIAG.plugin_run(root,["tests"],{},root/"private",collect_only=True)
            self.assertEqual(DIAG.safe_reason(missing.exception),"REPORT_MISSING_USAGE_RED")
            self.assertNotIn(secret,DIAG.hold_marker(missing.exception))

    def test_additive_ci_jobs_do_not_modify_old_graph(self):
        old=s.project_previous_ci(g._yaml(ROOT/s.WORKFLOW));proposed=D.additive_workflow(old)
        self.assertEqual(D.project_diagnostics(proposed),old)
        self.assertEqual(set(proposed['jobs'])-set(old['jobs']),D.JOB_KEYS)
        for k in old['jobs']:self.assertEqual(proposed['jobs'][k],old['jobs'][k])
        self.assertFalse(D.JOB_KEYS&set(proposed['jobs']['application']['needs']))
        for k in D.JOB_KEYS:
            job=proposed['jobs'][k];self.assertEqual(job['permissions'],{'contents':'read'});self.assertNotIn('outputs',job)
            self.assertEqual(job['if'],D.PULL_ONLY_IF);self.assertNotIn('environment',job)
            for guard in ("github.event_name == 'pull_request'","github.event.pull_request.number == 1499","github.event.pull_request.draft == true","github.run_attempt == 1"):
                self.assertIn(guard,job['if'])
            for step in job['steps']:
                if 'run' in step:
                    r=subprocess.run(['bash','-n'],input=step['run'],encoding='utf-8',capture_output=True)
                    self.assertEqual(r.returncode,0,r.stderr)
        # Product retains original controls and does not call canonical runner
        # in diagnostic clone; canonical product job remains exact unchanged.
        body=proposed['jobs'][D.PRODUCT]['steps'][3]['run']
        for clause in ('--bounding-set=-all','unshare --net','copy_candidate','--require-hashes','--overlay','--no-hardlinks','--profile product'):
            self.assertIn(clause,body)
        self.assertIn('--profile control',proposed['jobs'][D.CONTROL]['steps'][-2]['run'])
        for defect in ('permission','skip_required','scope','root_host_token','old_job','push_scope','remove_pr_guard'):
            bad=deepcopy(proposed)
            if defect=='permission':bad['jobs'][D.PRODUCT]['permissions']['actions']='write'
            if defect=='skip_required':bad['jobs'][D.CONTROL]['steps'].pop(1)
            if defect=='scope':bad['jobs'][D.PRODUCT]['steps'][3]['run']=body.replace('unshare --net','true #')
            if defect=='root_host_token':bad['jobs'][D.CONTROL]['env']['DO_HOST']='SYNTHETIC'
            if defect=='old_job':bad['jobs']['product-source']['timeout-minutes']=1
            if defect=='push_scope':bad['jobs'][D.PRODUCT]['if']="${{ github.event_name == 'push' }}"
            if defect=='remove_pr_guard':bad['jobs'][D.CONTROL].pop('if')
            with self.subTest(defect=defect),self.assertRaises(ValueError):D.project_diagnostics(bad)



class DiagnosticReceiptTests(unittest.TestCase):
    def fixture(self,prior=False):
        expected=ident();expected.pop("job");expected.update(head_branch=D.PULL_BRANCH,pull_number=D.PULL_NUMBER,run_attempt=1)
        if prior:expected.update(DR.PRIOR_EXACT)
        run_id=expected["run_id"];attempt_id=expected["run_attempt"]
        workflow_id=DR.PRIOR_WORKFLOW_ID if prior else 9
        manifest=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes());verification=g._ancestor_boundary_v3_validation(managed=True)
        _,_,_,historical_manifest=C.validate_row(manifest,**verification);oldpins=C.legacy_fixture_pins(historical_manifest)
        source=historical_sources(oldpins);sources={"current":source,"immutable":deepcopy(source)}
        from scripts import rc6_a14_guard_transition as source_transition
        policy={"scope_raw":(ROOT/".github/control-ci-scopes.json").read_bytes(),"plan_raw":source_transition.project_v3_plan((ROOT/"ops/policy/rc6-dual-suite-plan-v1.json").read_bytes()),
                "sdk_raw":(ROOT/"ops/policy/sdk-archive-tests.json").read_bytes()}
        # This synthetic REST fixture tests the ORIGINAL diagnostic producer
        # and its immutable receipt. Reconstruct its exact source, not the
        # new current CI job topology or the current successor witness.
        from scripts import rc6_a14_ci_workflow_transition as a14
        workflow_raw=(ROOT/s.WORKFLOW).read_bytes()
        if a14.digest(workflow_raw)==a14.NEW_RAW:workflow_raw=a14.project_raw(workflow_raw)
        base=s.project_previous_ci(g._ancestor_boundary_v3_yaml_bytes(workflow_raw));fixed=D.diagnostic_jobs(base)
        opts=dict(expected=expected,manifest=manifest,verification=verification,sources=sources,policy=policy,workflow_raw=workflow_raw)
        declarations=DR.independent_declarations(manifest,verification,sources,policy)
        prefix=f"/actions/runs/{run_id}";ap=prefix+f"/attempts/{attempt_id}";jp=ap+"/jobs?per_page=100";arp=prefix+"/artifacts?per_page=100"
        repo={"id":R.REPO_ID,"full_name":R.REPOSITORY};run={"id":run_id,"workflow_id":workflow_id,"run_attempt":attempt_id,"name":R.WORKFLOW_NAME,
             "head_sha":expected["candidate_sha"],"head_branch":expected["head_branch"],"event":"pull_request","status":"completed","conclusion":"failure",
             "repository":repo,"head_repository":repo,"path":s.WORKFLOW,"run_started_at":"2026-12-31T12:00:00Z","updated_at":"2026-12-31T12:59:00Z",
             "pull_requests":[{"number":expected["pull_number"],"head":{"sha":expected["candidate_sha"]},"base":{"sha":"d"*40}}]}
        if prior:
            pr=PriorDiagnosticMutablePullTests().prior_fixture()
            run["pull_requests"]=pr[0]["pull_requests"]
            opts["prior_live_event"]=pr[4]
        def t(minute):return f"2026-12-31T12:{minute:02d}:00Z"
        def base_job(i,name,first,last,outcome):return dict(id=i,name=name,run_id=run_id,run_attempt=attempt_id,head_sha=expected["candidate_sha"],status="completed",conclusion=outcome,started_at=t(first),completed_at=t(last))
        official=[]
        for i,name in enumerate(sorted(R.NEEDED_JOBS),1):
            if name=="Infrastructure preflight":times=(1,2,"success")
            elif name=="Repository tests / application when present":times=(40,42,"failure")
            else:times=(3,20,"failure")
            official.append(base_job(i,name,*times))
        artifacts=[];data={};zips={};reports={}
        for index,(role,(key,member)) in enumerate(DR.ROLES.items(),1):
            decl=declarations[role];nodes=sorted(decl);current=diagnostic_report(nodes);old=diagnostic_report(nodes)
            current['phases'][1][2]='failed';current['logs']=[list(current['phases'][1])];current['exit_code']=1
            value=DIAG.diagnostic_summary(role,dict(current=nodes,immutable=nodes),dict(current=current,immutable=old),decl)
            value.update(candidate_sha=expected['candidate_sha'],candidate_tree=expected['candidate_tree'],immutable_sha=a.BASE_SOURCE,immutable_tree=a.BASE_TREE,
                run_id=run_id,run_attempt=attempt_id,workflow_sha=expected['workflow_sha'],event=expected['event'],job=key,source_has_v3_custody=True,
                profile_pins_sha256=DIAG.profile_pins_digest(),parent_collection={label:{'selected_count':len(nodes)+100,'selected_sha256':'f'*64,'legacy_declarations_observed':len(decl)} for label in ('current','immutable')})
            reports[role]=value;buf=io.BytesIO()
            with zipfile.ZipFile(buf,'w',compression=zipfile.ZIP_DEFLATED) as z:z.writestr(member,s.canonical(value)+b"\n")
            packed=buf.getvalue();aid=77+index;zips[aid]=packed;contract=fixed[key];steps=[]
            for offset,step in enumerate(contract['steps'],1):
                steps.append({'name':step['name'],'number':offset,'status':'completed','conclusion':'success','started_at':t(3+offset*2),'completed_at':t(5+offset*2)})
            job=base_job(100+index,contract['name'],3,35,'success');job.update(steps=steps,labels=[contract['runs-on']],runner_name='GitHub Actions 1');official.append(job)
            upload=steps[-1];artifact={'id':aid,'name':f'rc6-v3-route-{role}-{run_id}-{attempt_id}','expired':False,'size_in_bytes':len(packed),'digest':'sha256:'+hashlib.sha256(packed).hexdigest(),
                'created_at':upload['started_at'],'updated_at':upload['completed_at'],'workflow_run':{'id':run_id,'head_sha':expected['candidate_sha'],'repository_id':R.REPO_ID,'head_repository_id':R.REPO_ID}}
            artifacts.append(deepcopy(artifact));data[f'/actions/artifacts/{aid}']=artifact
        cirow={'path':s.WORKFLOW,'type':'file','encoding':'base64','content':base64.b64encode(workflow_raw).decode(),'size':len(workflow_raw),
                'sha':hashlib.sha1(b'blob '+str(len(workflow_raw)).encode()+b'\0'+workflow_raw).hexdigest()}
        data.update({prefix:deepcopy(run),ap:deepcopy(run),jp:{'total_count':len(official),'jobs':official},arp:{'total_count':len(artifacts),'artifacts':artifacts},
            '/actions/workflows/ci.yml':{'id':workflow_id,'name':R.WORKFLOW_NAME,'path':s.WORKFLOW,'state':'active'},
            '/git/commits/'+expected['candidate_sha']:{'sha':expected['candidate_sha'],'tree':{'sha':expected['candidate_tree']}},
            '/git/commits/'+expected['workflow_sha']:{'sha':expected['workflow_sha'],'parents':[{'sha':'d'*40},{'sha':expected['candidate_sha']}]},
            '/contents/'+s.WORKFLOW+'?ref='+expected['candidate_sha']:deepcopy(cirow),'/contents/'+s.WORKFLOW+'?ref='+expected['workflow_sha']:deepcopy(cirow)})
        if prior:data["/git/commits/"+expected["workflow_sha"]]=pr[2]
        return opts,data,zips,reports,declarations,(prefix,ap,jp,arp)

    @staticmethod
    def client(data,zips,drift=None):
        class Client:
            def __init__(self):self.calls={}
            def get_json(self,path):
                path=path.removeprefix(R.PREFIX);self.calls[path]=self.calls.get(path,0)+1;out=deepcopy(data[path])
                if path==drift and self.calls[path]>1:out['updated_at']='2026-12-31T13:00:00Z'
                return out
            def get_zip(self,aid):return zips[aid]
        return Client()

    def test_diagnostic_receipt_rejects_push_foreign_pr_and_retry(self):
        opts,_,_,_,_,_=self.fixture();expected=opts["expected"]
        DR.expected_identity(expected)
        for changes in (dict(event="push",head_branch="main",pull_number=0,workflow_sha=expected["candidate_sha"]),
                        dict(head_branch="other"),dict(pull_number=1500),dict(run_attempt=2)):
            with self.subTest(changes=changes),self.assertRaises(DR.Hold):
                DR.expected_identity({**expected,**changes})

    def test_diagnostic_receipt_accepts_observed_red_not_authority(self):
        opts,data,zips,_,_,_=self.fixture();result=DR.verify_with_client(self.client(data,zips),**opts)
        self.assertEqual(result['run_conclusion'],'failure');self.assertEqual(result['remote_authentication'],'CALLER_CLIENT_MUST_BE_TRUSTED')
        self.assertEqual(set(result['roles']),{'product','control'});self.assertTrue(all(result[k] is False for k in DR.FALSE))
        self.assertEqual(result['roles']['product']['current_nodes'],218);self.assertEqual(result['roles']['control']['current_nodes'],149)
        self.assertEqual(result['legacy_parent_suite_equivalence'],'NO_VERIFICADO');self.assertEqual(len(result['roles']['product']['current_failed_or_skipped']),1)

    def test_prior_diagnostic_full_client_live_projection_and_post_zip_drift(self):
        opts,data,zips,_,_,paths=self.fixture(prior=True)
        base=self.client(data,zips)
        result=DR.verify_with_client(base,**opts)
        self.assertEqual(result["prior_pull_binding"]["kind"],"RUNNER_EVENT_PAIR")
        self.assertEqual(result["run_conclusion"],"failure")
        self.assertTrue(all(result[k] is False for k in DR.FALSE))
        self.assertEqual(set(result["roles"]),{"product","control"})
        self.assertEqual(base.calls[paths[1]],2)
        class Drift:
            def __init__(self,client):self.client=client;self.archives=0
            def get_zip(self,aid):self.archives+=1;return self.client.get_zip(aid)
            def get_json(self,path):
                value=self.client.get_json(path)
                if path==R.PREFIX+paths[1] and self.archives==2:
                    value["pull_requests"][0]["head"]["sha"]="e"*40
                return value
        drift=Drift(self.client(data,zips))
        with self.assertRaisesRegex(DR.Hold,"REST_DRIFT"):DR.verify_with_client(drift,**opts)
        self.assertEqual(drift.archives,2)
        # The ordinary same-run entry never accepts changed nested head.
        ordinary=dict(opts);ordinary.pop("prior_live_event")
        with self.assertRaisesRegex(DR.Hold,"PULL_IDENTITY"):DR.verify_with_client(self.client(data,zips),**ordinary)

    def test_diagnostic_receipt_rejects_drift_and_wrong_role_artifact(self):
        opts,data,zips,_,_,paths=self.fixture();prefix,ap,jp,arp=paths
        for defect in ('cancelled','attempt','wrong_sha','partial_jobs','job_failure','step_skip','step_clock','runner','artifact_count','artifact_expired','artifact_digest','artifact_wrong_run','artifact_clock','zip_swap','drift','pr_merge','false_green'):
            bad=deepcopy(data);zs=dict(zips);drift=None;diag=bad[jp]['jobs'][-1];aid=79
            if defect=='cancelled':bad[prefix]['conclusion']=bad[ap]['conclusion']='cancelled'
            if defect=='attempt':bad[ap]['run_attempt']=2
            if defect=='wrong_sha':bad[ap]['head_sha']='e'*40
            if defect=='partial_jobs':bad[jp]['total_count']+=1
            if defect=='job_failure':diag['conclusion']='failure'
            if defect=='step_skip':diag['steps'][0]['conclusion']='skipped'
            if defect=='step_clock':diag['steps'][-1]['started_at']='2026-12-31T12:00:00Z'
            if defect=='runner':diag['labels']=['self-hosted']
            if defect=='artifact_count':bad[arp]['total_count']+=1
            if defect=='artifact_expired':bad[f'/actions/artifacts/{aid}']['expired']=True
            if defect=='artifact_digest':bad[f'/actions/artifacts/{aid}']['digest']='sha256:'+'f'*64
            if defect=='artifact_wrong_run':bad[f'/actions/artifacts/{aid}']['workflow_run']['id']+=1
            if defect=='artifact_clock':bad[f'/actions/artifacts/{aid}']['created_at']=bad[arp]['artifacts'][-1]['created_at']='2026-12-31T12:03:00Z'
            if defect=='zip_swap':zs[aid]=zs[78]
            if defect=='drift':drift=ap
            if defect=='pr_merge':bad['/git/commits/'+opts['expected']['workflow_sha']]['parents'][0]['sha']='e'*40
            if defect=='false_green':bad[prefix]['conclusion']=bad[ap]['conclusion']='success'
            with self.subTest(defect=defect),self.assertRaises(DR.Hold):DR.verify_with_client(self.client(bad,zs,drift),**opts)

    def test_role_failure_is_bound_to_actual_fingerprint_and_phase(self):
        opts,_,_,reports,dec,_=self.fixture();r=reports['product'];exp=opts['expected']
        for defect in ('old_schema','wrong_job','wrong_profile','wrong_identity','unknown_node','digest','phase','failure','missing','alias','authority','v3_false'):
            bad=deepcopy(r)
            if defect=='old_schema':bad['schema']='rc6.v3-route-diagnostic.v1'
            if defect=='wrong_job':bad['job']=D.CONTROL
            if defect=='wrong_profile':bad['profile']='control'
            if defect=='wrong_identity':bad['candidate_sha']='e'*40
            if defect=='unknown_node':bad['current']['phase_fingerprints'][0]['node_sha256']='f'*64
            if defect=='digest':bad['current']['node_fingerprints_sha256']='f'*64
            if defect=='phase':bad['current']['phase_fingerprints'].pop()
            if defect=='failure':bad['current']['failed_or_skipped'].pop()
            if defect=='missing':bad['current_missing_declarations'].append(next(iter(dec['product'])))
            if defect=='alias':bad['immutable']['node_fingerprints'][0]['base']=bad['immutable']['node_fingerprints'][1]['base']
            if defect=='authority':bad['selector_admission']=True
            if defect=='v3_false':bad['source_has_v3_custody']=False
            with self.subTest(defect=defect),self.assertRaises(DR.Hold):DR.verify_role(bad,role='product',expected=exp,declared=dec['product'])

class PriorDiagnosticMutablePullTests(unittest.TestCase):
    """Synthetic runner event + prior run records; no API/session authority."""

    def prior_fixture(self):
        expected = {
            "repository": R.REPOSITORY, "repository_id": R.REPO_ID,
            "workflow": s.WORKFLOW, "event": "pull_request",
            "head_branch": D.PULL_BRANCH, "pull_number": D.PULL_NUMBER,
            "candidate_sha": "c5d37e95ca89a77c6171a21d4e50ea40492c9647",
            "candidate_tree": "bd48333d2618fd89fe9316ec39a5503ac6bbf6f8",
            "workflow_sha": "fbccf04212b2ec89a21c0956197b1a412fdc8150",
            "run_id": 52982247380, "run_attempt": 1,
        }
        repo = {"id": R.REPO_ID, "url": "https://api.github.com/repos/mbalbo2023/Porota-trading",
                "name": "Porota-trading"}
        historical_base = "22937d5d15ad3b5c02784cc2e286f34785234cf1"
        current_head = "dac9c302b5ead47f66d604740560997011bdc375"
        pr = {"id": 6162143013, "number": 1499, "url": repo["url"] + "/pulls/1499",
              "head": {"sha": current_head, "ref": D.PULL_BRANCH, "repo": deepcopy(repo)},
              "base": {"sha": historical_base, "ref": "main", "repo": deepcopy(repo)}}
        event = {"number": 1499, "repository": {**repo, "full_name": R.REPOSITORY},
                 "pull_request": {**deepcopy(pr), "draft": True, "state": "open"}}
        for side in ("head", "base"):
            event["pull_request"][side]["repo"]["full_name"] = R.REPOSITORY
        run = {"pull_requests": [deepcopy(pr)]}
        attempt = deepcopy(run)
        merge = {"sha": expected["workflow_sha"], "tree": {"sha": expected["candidate_tree"]},
                 "parents": [{"sha": historical_base}, {"sha": expected["candidate_sha"]}]}
        return run, attempt, merge, expected, event

    def test_prior_diagnostic_nested_live_projection_and_historical_projection(self):
        run, attempt, merge, expected, event = self.prior_fixture()
        observed = DR.verify_prior_pull(run, attempt, merge, expected, event)
        self.assertEqual(observed["kind"], "RUNNER_EVENT_PAIR")
        self.assertEqual(observed["historical_base_sha"], merge["parents"][0]["sha"])
        for row in (run, attempt):
            row["pull_requests"][0]["head"]["sha"] = expected["candidate_sha"]
        self.assertEqual(DR.verify_prior_pull(run, attempt, merge, expected, event)["kind"], "HISTORICAL_PAIR")

    def test_prior_diagnostic_rejects_scope_pair_snapshot_and_merge_drift(self):
        for defect in ("other_id", "other_number", "other_url", "head_ref", "base_ref",
                       "head_repo", "base_repo", "mixed_pair", "unknown_head", "split_snapshot",
                       "extra_pr", "null_repo", "bad_sha", "mutable_parent", "wrong_merge_tree",
                       "wrong_merge", "wrong_historical_head", "reversed", "three_parents",
                       "current_run", "event_foreign_repo", "event_not_draft", "event_closed",
                       "event_foreign_number", "event_foreign_pr_id", "event_bad_full_name"):
            run, attempt, merge, expected, event = self.prior_fixture()
            if defect in ("other_id", "other_number", "other_url", "head_ref", "base_ref", "head_repo", "base_repo",
                          "mixed_pair", "unknown_head", "extra_pr", "null_repo", "bad_sha"):
                for row in (run, attempt):
                    pr = row["pull_requests"][0]
                    if defect == "other_id": pr["id"] += 1
                    if defect == "other_number": pr["number"] += 1
                    if defect == "other_url": pr["url"] += "0"
                    if defect == "head_ref": pr["head"]["ref"] = "wrong"
                    if defect == "base_ref": pr["base"]["ref"] = "wrong"
                    if defect == "head_repo": pr["head"]["repo"]["id"] += 1
                    if defect == "base_repo": pr["base"]["repo"]["url"] = "wrong"
                    if defect == "mixed_pair": pr["base"]["sha"] = "d"*40
                    if defect == "unknown_head": pr["head"]["sha"] = "d"*40
                    if defect == "extra_pr": row["pull_requests"].append(deepcopy(pr))
                    if defect == "null_repo": pr["head"]["repo"] = None
                    if defect == "bad_sha": pr["head"]["sha"] = "x"
            elif defect == "split_snapshot": attempt["pull_requests"][0]["head"]["sha"] = expected["candidate_sha"]
            elif defect == "mutable_parent": merge["parents"][0]["sha"] = "d"*40
            elif defect == "wrong_merge_tree": merge["tree"]["sha"] = "d"*40
            elif defect == "wrong_merge": merge["sha"] = "d"*40
            elif defect == "wrong_historical_head": merge["parents"][1]["sha"] = "d"*40
            elif defect == "reversed": merge["parents"].reverse()
            elif defect == "three_parents": merge["parents"].append({"sha": "d"*40})
            elif defect == "current_run": expected["run_id"] += 1
            elif defect == "event_foreign_repo": event["repository"]["id"] += 1
            elif defect == "event_not_draft": event["pull_request"]["draft"] = False
            elif defect == "event_closed": event["pull_request"]["state"] = "closed"
            elif defect == "event_foreign_number": event["number"] += 1
            elif defect == "event_foreign_pr_id": event["pull_request"]["id"] += 1
            elif defect == "event_bad_full_name": event["pull_request"]["head"]["repo"]["full_name"] = "other/repo"
            with self.subTest(defect=defect), self.assertRaises(DR.Hold):
                DR.verify_prior_pull(run, attempt, merge, expected, event)


class TestControlRouteChildEnvironment(unittest.TestCase):
    """Credential propagation proof uses only names and synthetic fixtures."""

    def test_control_collect_and_execute_use_canonical_environment(self):
        from scripts import rc6_main_ci_scope as scope
        allowed={"PATH":os.defpath,"HOME":"/synthetic-home","LANG":"C.UTF-8",
                 "LC_ALL":"C.UTF-8","LC_MESSAGES":"C","TZ":"UTC",
                 "TMPDIR":"/synthetic-tmp","TEMP":"/synthetic-temp","SYSTEMROOT":"/synthetic-system"}
        # None of these names is rejected by the existing CONTROL top-level
        # check (HOST_ALIASES / GH_TOKEN / GITHUB_TOKEN / pytest overrides).
        forbidden={"ACTIONS_RUNTIME_TOKEN","AWS_SESSION_TOKEN","IOL_ACCESS_TOKEN",
                   "PPI_API_SECRET","RC6_PRIOR_DIAGNOSTIC_TOKEN",
                   "PYTHONPATH","PYTHONHOME","RC6_CI_SDK_SCOPE",
                   "RC6_CONTROL_HISTORICAL_NODEIDS","EXTERNAL_FIXTURE_PATH"}
        sentinel="SYNTHETIC_PRIVATE_ENV_FIXTURE"
        combined={**allowed,**{key:sentinel for key in forbidden}}
        # The caller-supplied selector must be discarded, then replaced by the
        # exact reviewed selector in collection only.
        blocked=forbidden-{"PYTHONPATH","RC6_CONTROL_HISTORICAL_NODEIDS"}
        old="tests/test_control.py::test_historical"
        node="tests/test_control.py::test_current"
        seen=[]
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);(root/".github").mkdir();(root/".github/control-ci-pytest.ini").write_text("[pytest]\n")
            def child(argv,**kwargs):
                actual=kwargs["env"];collect="--collect-only" in argv
                # Never include fixture values in assertion diagnostics, even
                # on RED. Compare key sets and boolean predicates only.
                evidence=(collect,bool(set(actual)&blocked),any(sentinel in v for v in actual.values()),
                          all(actual.get(k)==v for k,v in allowed.items()),
                          "--noconftest" in argv and "--rootdir" in argv and str(root/".github/control-ci-pytest.ini") in argv,
                          actual["PYTHONPATH"]==str(root/("collection" if collect else "execution")),
                          actual.get("PYTHONDONTWRITEBYTECODE")=="1")
                if collect:
                    self.assertIn("scripts.rc6_main_ci_scope",argv)
                    self.assertTrue(json.loads(actual["RC6_CONTROL_HISTORICAL_NODEIDS"])==[old])
                    self.assertIn("tests/test_control.py",argv)
                    record=dict(collected=[old,node],selected=[node],deselected=1,
                                phases=[],logs=[],collect_errors=0,exit_code=0)
                else:
                    self.assertNotIn("RC6_CONTROL_HISTORICAL_NODEIDS",actual)
                    self.assertNotIn("scripts.rc6_main_ci_scope",argv)
                    self.assertIn(node,argv)
                    record=dict(collected=[node],selected=[node],deselected=0,
                                phases=[[node,p,"passed",False] for p in ("setup","call","teardown")],
                                logs=[],collect_errors=0,exit_code=0)
                file=Path(actual["RC6_V3_ROUTE_REPORT"])
                fd=os.open(file,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                with os.fdopen(fd,"w") as stream:json.dump(record,stream)
                seen.append(evidence)
                return subprocess.CompletedProcess(argv,0)
            with patch.dict(os.environ,combined,clear=True),patch.object(scope,"control_scope_inventory",return_value=(["tests/test_control.py"],[])),patch.object(scope,"historical_workflow_cases",return_value=(old,)),patch.object(DIAG.subprocess,"run",side_effect=child):
                # Capture only the sanitized static hold code on baseline RED.
                self.assertEqual(DIAG.collect_control(root,root/"historical",root/"collection",label="current"),[node])
                receipt=DIAG.execute_legacy(root,"control","a"*40,"b"*40,root/"execution",[node])
                self.assertEqual(receipt["selected"],[node])
        self.assertEqual([row[0] for row in seen],[True,False])
        for collect,forbidden_present,sentinel_present,ordinary,profile,plugin_path,bytecode in seen:
            with self.subTest(mode="collection" if collect else "execution"):
                self.assertFalse(forbidden_present)
                self.assertFalse(sentinel_present)
                self.assertTrue(ordinary and profile and plugin_path and bytecode)

    def test_shared_allowlist_does_not_mutate_input_or_expand_canonical_scope(self):
        ordinary=("PATH","HOME","LANG","LC_ALL","LC_MESSAGES","TZ","TMPDIR","TMP","TEMP","SYSTEMROOT")
        original={k:"fixture" for k in (*ordinary,"GITHUB_ACTIONS","PYTHONPATH","ACTIONS_RUNTIME_TOKEN","PYTEST_ADDOPTS","RC6_CONTROL_HISTORICAL_NODEIDS")}
        baseline=original.copy()
        filtered=s.control_child_environment(original)
        self.assertEqual(set(filtered),set(ordinary))
        self.assertEqual(original,baseline)
