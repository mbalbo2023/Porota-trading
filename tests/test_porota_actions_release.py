import base64
import copy
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
import warnings
import urllib.error
from unittest import mock
import zipfile
from pathlib import Path


REPO = "mbalbo2023/Porota-trading"
SHA = "a" * 40


class ActionsReleaseTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "scripts/porota_actions_release.py"
        self.assertTrue(path.is_file(), "missing executable Actions release consumer")
        spec = importlib.util.spec_from_file_location("actions_release", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.run = {"id": 123, "run_attempt": 1, "status": "completed", "conclusion": "success",
                    "event": "pull_request", "head_sha": SHA,
                    "head_repository": {"full_name": REPO},
                    "path": ".github/workflows/porota-predeploy-v2.yml"}
        self.artifact = {"id": 456, "name": "porota-predeploy-v2-" + SHA, "expired": False,
                         "size_in_bytes": 1234, "digest": "sha256:" + "b" * 64,
                         "workflow_run": {"id": 123, "head_sha": SHA}}

    def test_exact_completed_candidate_is_accepted(self):
        self.mod.validate_run(self.run, SHA)
        self.mod.validate_artifact(self.artifact, self.run, SHA)

    def test_failed_foreign_or_different_source_run_rejected(self):
        for key, value in [("head_sha", "c" * 40), ("conclusion", "failure"),
                           ("status", "in_progress"), ("event", "pull_request_target"),
                           ("path", ".github/workflows/ci.yml"), ("run_attempt", True),
                           ("head_repository", {"full_name": "foreign/repo"})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                run = copy.deepcopy(self.run)
                run[key] = value
                self.mod.validate_run(run, SHA)

    def test_artifact_must_belong_to_exact_source_and_run(self):
        for key, value in [("name", "different"), ("expired", True), ("size_in_bytes", 0),
                           ("id", True), ("digest", "not-a-digest"),
                           ("workflow_run", {"id": 124, "head_sha": SHA})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                artifact = copy.deepcopy(self.artifact)
                artifact[key] = value
                self.mod.validate_artifact(artifact, self.run, SHA)

    def test_archive_digest_checked_before_extract(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "artifact.zip"
            with zipfile.ZipFile(archive, "w") as handle:
                handle.writestr("release.json", "{}")
            with self.assertRaises(ValueError):
                self.mod.extract_artifact(archive, Path(directory) / "out", "sha256:" + "0" * 64)
            self.assertFalse((Path(directory) / "out").exists())

    def test_archive_path_traversal_and_extra_member_rejected(self):
        for name in ("../escape", "/escape", "unexpected.json"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                archive = Path(directory) / "artifact.zip"
                with zipfile.ZipFile(archive, "w") as handle:
                    handle.writestr(name, "unsafe")
                digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
                with self.assertRaises(ValueError):
                    self.mod.extract_artifact(archive, Path(directory) / "out", digest)

    def test_archive_requires_all_six_members_and_rejects_duplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "artifact.zip"
            with zipfile.ZipFile(archive, "w") as handle:
                for name in self.mod.MEMBERS:
                    handle.writestr(name, "{}")
            digest = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
            out = Path(directory) / "out"
            self.mod.extract_artifact(archive, out, digest)
            self.assertEqual({p.name for p in out.iterdir()}, set(self.mod.MEMBERS))

    def test_receipt_run_attempt_binding_is_not_self_asserted(self):
        receipt = {"source_sha": SHA, "build_run_id": 123, "build_run_attempt": 1}
        self.mod.validate_release_run(receipt, self.run)
        receipt["build_run_attempt"] = 2
        with self.assertRaises(ValueError):
            self.mod.validate_release_run(receipt, self.run)

    def test_verified_bundle_extracts_without_changing_release_members(self):
        from tests.test_porota_release import ReleaseTests
        fixture = ReleaseTests('test_exact_bytes_and_real_checkout_identity_are_accepted')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.create()
        fixture.verify()
        source = self.mod.extract_source_bundle(fixture.output)
        self.assertEqual(source, fixture.output.parent/'source')
        self.assertEqual((source/'app.py').read_bytes(), (fixture.repo/'app.py').read_bytes())
        fixture.verify()


class ConfiguredPromoteEvidenceTests(unittest.TestCase):
    """Synthetic post-consumer evidence only; no live custody or admission."""

    def fixture(self):
        from scripts import rc6_dual_suite_plan as dual
        from scripts import porota_release as release
        # Fixed synthetic post-consumer observations, separate from the
        # historical/current control test modules themselves.
        roles = (
            ("COLLECTOR","Independent control collection","control-collector",51,
             ("Collect exact historical control partition","Collect exact current control partition",
              "Seal independent collection pair","Upload immutable collection evidence")),
            ("CUSTODIAN","Independent collection custody","collection-custodian",52,
             ("Verify immutable collection evidence","Pin independent collection anchor","Publish immutable collection anchor")),
            ("EXECUTOR","Independent control execution","control-executor",53,
             ("Run exact historical control partition","Run exact current control partition",
              "Seal exact control execution pair","Upload immutable execution evidence")),
            ("ISSUER","Independent control receipt issuer","control-issuer",54,
             ("Verify independent control evidence","Upload immutable same-run control receipt")),
            ("CONSUMER","Exact artifact predeploy gate","artifact-gate",55,
             ("Verify immutable same-run control receipt","Upload one validated artifact")),
            ("SUMMARY","RC6 required release evidence (offhost)","release-evidence-required",56,
             ("Require the evidence appropriate to the verified change",)),
        )
        plan={"historical_commit":dual.HISTORY,"historical_tree":dual.HISTORY_TREE}
        expected={"repository":REPO,"workflow_path":dual.CONTROL_WORKFLOW,
                  "candidate_sha":"c"*40,"candidate_tree_sha":"d"*40,"run_id":712,"run_attempt":1}
        workflow={"name":"Porota Predeploy V2","on":{"workflow_dispatch":{}},"jobs":{}}
        rows=[]
        stamp=lambda minute:f"2026-12-27T20:{minute:02d}:00Z"
        for i,(role,name,key,job_id,steps) in enumerate(roles):
            row={"name":name,"runs-on":"ubuntu-24.04",
                 "steps":[{"name":step,"run":"echo synthetic fixture"} for step in steps]}
            if i:row["needs"]=roles[i-1][2]
            if role=="SUMMARY":row["if"]="${{ always() }}"
            workflow["jobs"][key]=row
            rows.append({"id":job_id,"name":name,"run_id":712,"run_attempt":1,
                         "head_sha":"a"*40,"workflow_name":"Porota Predeploy V2","status":"completed",
                         "conclusion":"success","started_at":stamp(2+2*i),"completed_at":stamp(3+2*i),
                         "steps":[{"name":step,"number":j,"status":"completed","conclusion":"success"}
                                  for j,step in enumerate(steps,1)]})
        workflow_source=json.dumps(workflow,sort_keys=True).encode()
        trust={"schema":"rc6.control-topology-trust.v2","identity":copy.deepcopy(expected),
               "main_sha":"a"*40,"main_tree_sha":"b"*40,"workflow_id":18,
               "workflow_blob_sha":hashlib.sha1(b"blob "+str(len(workflow_source)).encode()+b"\0"+workflow_source).hexdigest(),
               "workflow_sha256":hashlib.sha256(workflow_source).hexdigest(),
               "plan_sha256":dual.canonical_digest(plan),"role_job_ids":{r[0]:r[3] for r in roles}}
        repo={"full_name":REPO}
        run={"id":712,"run_attempt":1,"workflow_id":18,"name":"Porota Predeploy V2",
             "path":dual.CONTROL_WORKFLOW+"@refs/heads/main","head_branch":"main","head_sha":"a"*40,
             "repository":repo,"head_repository":repo,"event":"workflow_dispatch","status":"completed",
             "conclusion":"success","created_at":stamp(0),"run_started_at":stamp(1),"updated_at":stamp(15)}
        f={"plan":plan,"expected":expected,"trust":trust,"run":run,"attempt":copy.deepcopy(run),
           "workflow_source":workflow_source,"jobs":{"total_count":6,"jobs":rows}}
        manifest = {
            "schema": "porota.release.v1", "source_sha": "c"*40, "source_tree": "d"*40,
            "image_id": "sha256:"+"b"*64, "image_size_bytes": 900,
            "build_run_id": 712, "build_run_attempt": 1,
            "operating_mode":"PRODUCTION_PAPER", "execution_mode":"SIMULATION",
            "real_orders_sent_required":0, "real_order_capability":"BLOCKED",
            "members": {name: {"sha256":"a"*64, "bytes":100} for name in release.MEMBERS},
        }
        release_json = json.dumps(manifest,sort_keys=True).encode()
        artifact = {"id": 7102, "name": "porota-predeploy-v2-"+"c"*40, "expired": False,
                    "size_in_bytes": 130000000, "digest":"sha256:"+"b"*64,
                    "workflow_run":{"id":712,"head_sha":"a"*40},
                    "created_at":"2026-12-27T20:10:10Z","updated_at":"2026-12-27T20:10:20Z"}
        return {**{k:f[k] for k in ("expected","plan","workflow_source","run","attempt","jobs")},
            "trust": {"schema":"rc6.configured-promote-trust.v2","topology":f["trust"],
                "promotion_main_sha":"f"*40,"promotion_main_tree_sha":"d"*40,
                "artifact_id":artifact["id"],"artifact_digest":artifact["digest"],
                "artifact_size_bytes":artifact["size_in_bytes"],"release_sha256":hashlib.sha256(release_json).hexdigest()},
            "main_ref":{"ref":"refs/heads/main","object":{"type":"commit","sha":"f"*40}},
            "commits":{"dispatch":{"sha":"a"*40,"tree":{"sha":"b"*40}},
                       "candidate":{"sha":"c"*40,"tree":{"sha":"d"*40}},
                       "promotion":{"sha":"f"*40,"tree":{"sha":"d"*40}}},
            "comparison":{"status":"ahead","base_commit":{"sha":"c"*40},
                          "merge_base_commit":{"sha":"c"*40},"ahead_by":1,"behind_by":0,
                          "total_commits":1,"commits":[{"sha":"f"*40}]},
            "artifact_listing":{"total_count":1,"artifacts":[copy.deepcopy(artifact)]},
            "artifact":artifact,"archive_observation":{"size_in_bytes":130000000,"digest":artifact["digest"]},
            "release_json":release_json}

    def verify(self, f):
        from scripts import rc6_configured_promote_evidence as promote
        return promote.verify_configured_promote_evidence(**f)

    def test_configured_promote_main_dispatch_and_candidate_are_distinct(self):
        f = self.fixture()
        result = self.verify(f)
        self.assertEqual(result["status"],"CONFIGURED_PROMOTE_EVIDENCE_MATCH_ONLY")
        self.assertEqual(result["dispatch_main_sha"],"a"*40)
        self.assertEqual(result["candidate_sha"],"c"*40)
        self.assertEqual(result["promotion_main_sha"],"f"*40)
        self.assertEqual(result["source_tree"],"d"*40)
        self.assertEqual(result["trusted_provenance"],"NO_VERIFICADO")
        for key in ("release_authority", "artifact_admission", "runtime_authority",
                    "physical_custody_certified", "automatic_go", "archive_bytes_verified",
                    "runtime_verified", "same_run_artifact_verified", "application_exclusions_activated"):
            self.assertIs(result[key],False)

    def test_configured_promote_rejects_wrong_trust_and_main_lineage(self):
        cases = (
            ("wrong-schema",lambda f:f["trust"].update(schema="porota.release.download.v1")),
            ("extra-trust-key",lambda f:f["trust"].update(automatic_go=True)),
            ("promotion-tree",lambda f:f["trust"].update(promotion_main_tree_sha="e"*40)),
            ("main-ref-drift",lambda f:f["main_ref"]["object"].update(sha="a"*40)),
            ("wrong-ref",lambda f:f["main_ref"].update(ref="refs/heads/legacy")),
            ("dispatch-tree",lambda f:f["commits"]["dispatch"]["tree"].update(sha="a"*40)),
            ("candidate-tree",lambda f:f["commits"]["candidate"]["tree"].update(sha="e"*40)),
            ("promotion-tree-observed",lambda f:f["commits"]["promotion"]["tree"].update(sha="b"*40)),
            ("candidate-not-ancestor",lambda f:f["comparison"].update(status="diverged",behind_by=1)),
            ("wrong-compare-base",lambda f:f["comparison"]["base_commit"].update(sha="b"*40)),
            ("wrong-merge-base",lambda f:f["comparison"]["merge_base_commit"].update(sha="b"*40)),
            ("bool-ahead",lambda f:f["comparison"].update(ahead_by=True)),
            ("wrong-compare-head",lambda f:f["comparison"]["commits"][-1].update(sha="e"*40)),
            ("truncated-compare",lambda f:f["comparison"].update(total_commits=2)),
        )
        for label, change in cases:
            with self.subTest(label=label):
                f=self.fixture();change(f)
                with self.assertRaises(ValueError):self.verify(f)

    def test_configured_promote_requires_completed_post_consumer_and_upload(self):
        cases=(
            ("wrong-run-sha",lambda f:f["run"].update(head_sha="c"*40)),
            ("rerun",lambda f:f["attempt"].update(run_attempt=2)),
            ("summary-missing",lambda f:f["jobs"]["jobs"].pop()),
            ("summary-red",lambda f:f["jobs"]["jobs"][-1].update(conclusion="failure")),
            ("summary-skipped",lambda f:f["jobs"]["jobs"][-1].update(conclusion="skipped")),
            ("issuer-pin",lambda f:f["trust"]["topology"]["role_job_ids"].update(ISSUER=2)),
            ("consumer-upload-absent",lambda f:f["jobs"]["jobs"][-2]["steps"].pop()),
            ("consumer-upload-skipped",lambda f:f["jobs"]["jobs"][-2]["steps"][-1].update(conclusion="skipped")),
            ("upload-before-verify",lambda f:f["jobs"]["jobs"][-2]["steps"][-1].update(number=0)),
        )
        for label, change in cases:
            with self.subTest(label=label):
                f=self.fixture();change(f)
                with self.assertRaises(ValueError):self.verify(f)

    def test_configured_promote_static_upload_cannot_be_replaced_by_observed_step_name(self):
        f=self.fixture()
        workflow=json.loads(f["workflow_source"])
        workflow["jobs"]["artifact-gate"]["steps"].pop()
        f["workflow_source"]=json.dumps(workflow,sort_keys=True).encode()
        f["trust"]["topology"]["workflow_blob_sha"]=hashlib.sha1(
            b"blob "+str(len(f["workflow_source"])).encode()+b"\0"+f["workflow_source"]).hexdigest()
        f["trust"]["topology"]["workflow_sha256"]=hashlib.sha256(f["workflow_source"]).hexdigest()
        with self.assertRaises(ValueError):self.verify(f)

    def test_configured_promote_immutable_artifact_matches_dispatch_main_not_candidate(self):
        cases=(
            ("artifact-expired",lambda f:f["artifact"].update(expired=True)),
            ("wrong-name",lambda f:f["artifact"].update(name="porota-predeploy-v2-"+"a"*40)),
            ("candidate-as-run-head",lambda f:f["artifact"]["workflow_run"].update(head_sha="c"*40)),
            ("wrong-run",lambda f:f["artifact"]["workflow_run"].update(id=711)),
            ("listing-incomplete",lambda f:f["artifact_listing"].update(total_count=2)),
            ("duplicate-artifact",lambda f:(f["artifact_listing"]["artifacts"].append(dict(f["artifact"],id=7103)),f["artifact_listing"].update(total_count=2))),
            ("old-attempt",lambda f:f["artifact"].update(created_at="2026-12-27T20:01:10Z")),
            ("same-id-different-digest",lambda f:f["artifact"].update(digest="sha256:"+"c"*64)),
            ("externally-wrong-id",lambda f:f["trust"].update(artifact_id=7103)),
            ("observed-wrong-bytes",lambda f:f["archive_observation"].update(digest="sha256:"+"c"*64)),
            ("observed-size",lambda f:f["archive_observation"].update(size_in_bytes=1)),
            ("bool-artifact-size",lambda f:f["trust"].update(artifact_size_bytes=True)),
        )
        for label, change in cases:
            with self.subTest(label=label):
                f=self.fixture();change(f)
                with self.assertRaises(ValueError):self.verify(f)

    def test_configured_promote_release_manifest_binds_source_tree_run_and_paper(self):
        mutations={"source_sha":"a"*40,"source_tree":"e"*40,"build_run_id":713,"build_run_attempt":2,
                   "real_orders_sent_required":False,"operating_mode":"LIVE","execution_mode":"REAL",
                   "real_order_capability":"ENABLED","image_id":"bad"}
        for key,value in mutations.items():
            with self.subTest(key=key):
                f=self.fixture();release=json.loads(f["release_json"]);release[key]=value
                f["release_json"]=json.dumps(release).encode()
                f["trust"]["release_sha256"]=hashlib.sha256(f["release_json"]).hexdigest()
                with self.assertRaises(ValueError):self.verify(f)
        f=self.fixture();f["release_json"]+=b" "
        with self.assertRaises(ValueError):self.verify(f)
        f=self.fixture();f["release_json"]=f["release_json"].replace(b'"schema": "porota.release.v1"',b'"schema": "porota.release.v1", "schema": "porota.release.v1"')
        f["trust"]["release_sha256"]=hashlib.sha256(f["release_json"]).hexdigest()
        with self.assertRaises(ValueError):self.verify(f)


    def archive_fixture(self):
        """Real tiny immutable fixture, not a host observation or release run."""
        from tests.test_porota_release import ReleaseTests
        fixture = ReleaseTests('test_exact_bytes_and_real_checkout_identity_are_accepted')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        f = self.fixture()
        fixture.api().create_release(fixture.output, fixture.repo, image_id=fixture.image_id,
            image_size_bytes=123456, run_id=f["expected"]["run_id"], run_attempt=1)
        sha, tree = fixture.sha, fixture.tree
        f["expected"].update(candidate_sha=sha, candidate_tree_sha=tree)
        f["trust"]["topology"]["identity"] = copy.deepcopy(f["expected"])
        f["trust"]["promotion_main_tree_sha"] = tree
        f["commits"]["candidate"] = {"sha": sha, "tree": {"sha": tree}}
        f["commits"]["promotion"]["tree"]["sha"] = tree
        f["comparison"]["base_commit"]["sha"] = sha
        f["comparison"]["merge_base_commit"]["sha"] = sha
        f["artifact"]["name"] = "porota-predeploy-v2-" + sha
        f.pop("release_json")
        f.pop("archive_observation")
        archive = fixture.root / "artifact.zip"
        f["archive_path"] = archive
        f["repository"] = fixture.repo
        f["max_extracted_bytes"] = 4 * 1024 * 1024
        self.write_archive(fixture, f)
        return fixture, f

    def write_archive(self, fixture, f, *, mutate=None):
        entries = [(p.name, p.read_bytes()) for p in sorted(fixture.output.iterdir())]
        if mutate is not None:
            entries = mutate(entries)
        with zipfile.ZipFile(f["archive_path"], "w", compression=zipfile.ZIP_DEFLATED) as zipped:
            for name, value in entries:
                zipped.writestr(name, value)
        raw = f["archive_path"].read_bytes()
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        f["artifact"].update(size_in_bytes=len(raw), digest=digest)
        f["trust"].update(artifact_size_bytes=len(raw), artifact_digest=digest,
            release_sha256=hashlib.sha256((fixture.output / "release.json").read_bytes()).hexdigest())
        f["artifact_listing"]["artifacts"] = [copy.deepcopy(f["artifact"])]

    def verify_archive(self, f):
        from scripts import rc6_configured_promote_evidence as promote
        return promote.verify_configured_promote_archive(**f)

    def test_archive_wrapper_verifies_actual_bytes_and_git_source_but_never_authorizes(self):
        fixture, f = self.archive_fixture()
        before = set(fixture.root.iterdir())
        result = self.verify_archive(f)
        self.assertEqual(before, set(fixture.root.iterdir()))
        self.assertEqual(result["status"], "CONFIGURED_PROMOTE_ARCHIVE_BYTES_MATCH_ONLY")
        self.assertEqual(result["candidate_sha"], fixture.sha)
        self.assertEqual(result["source_tree"], fixture.tree)
        self.assertEqual(result["image_id"], fixture.image_id)
        self.assertIs(result["archive_bytes_verified"], True)
        self.assertEqual(result["trusted_provenance"], "NO_VERIFICADO")
        for key in ("release_authority", "artifact_admission", "physical_custody_certified",
                    "automatic_go", "runtime_authority", "runtime_verified",
                    "same_run_artifact_verified", "application_exclusions_activated"):
            self.assertIs(result[key], False)

    def test_archive_wrapper_rejects_outer_bytes_not_matching_external_pins(self):
        for label, change, reason in (
            ("sha", lambda f: f["trust"].update(artifact_digest="sha256:" + "9"*64), "ARCHIVE_DIGEST"),
            ("size", lambda f: f["trust"].update(artifact_size_bytes=1), "ARCHIVE_SIZE"),
        ):
            with self.subTest(label=label):
                _, f = self.archive_fixture()
                change(f)
                with self.assertRaisesRegex(ValueError, reason): self.verify_archive(f)

    def test_archive_wrapper_rejects_resealed_corrupt_member_bytes(self):
        fixture, f = self.archive_fixture()
        def change(entries):
            return [(name, bytes([value[0] ^ 1]) + value[1:] if name == "code-tests.json" else value)
                    for name, value in entries]
        self.write_archive(fixture, f, mutate=change)
        # ZIP metadata, external archive digest and exact manifest pin are
        # coherent; the member verifier must reject corrupt contents.
        with self.assertRaisesRegex(ValueError, "ARCHIVE_MEMBER_VERIFICATION"):
            self.verify_archive(f)

    def test_archive_wrapper_requires_real_repository_candidate(self):
        fixture, f = self.archive_fixture()
        f["repository"] = fixture.output
        with self.assertRaisesRegex(ValueError, "ARCHIVE_MEMBER_VERIFICATION"):
            self.verify_archive(f)
        f["repository"] = None
        with self.assertRaisesRegex(ValueError, "REPOSITORY_REQUIRED"):
            self.verify_archive(f)

    def test_archive_wrapper_requires_exact_zip_member_set_and_sizes(self):
        def link_entry(rows):
            link = zipfile.ZipInfo("functional.json")
            link.create_system = 3
            link.external_attr = 0o120777 << 16
            return [(link if name == "functional.json" else name, data) for name, data in rows]
        cases = (
            ("missing", lambda rows: rows[:-1], "ARCHIVE_MEMBER_SET"),
            ("extra", lambda rows: [*rows, ("extra", b"x")], "ARCHIVE_MEMBER_SET"),
            ("duplicate", lambda rows: [*rows[:-1], rows[0]], "ARCHIVE_MEMBER_SET"),
            ("link", link_entry, "ARCHIVE_MEMBER_TYPE"),
            ("size", lambda rows: [(n, b"x"+v if n=="functional.json" else v) for n,v in rows], "ARCHIVE_MEMBER_SIZE"),
        )
        for label, mutation, reason in cases:
            with self.subTest(label=label):
                fixture, f = self.archive_fixture()
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", message="Duplicate name:", category=UserWarning)
                    self.write_archive(fixture, f, mutate=mutation)
                with self.assertRaisesRegex(ValueError, reason): self.verify_archive(f)

    def test_archive_wrapper_checks_external_pins_before_member_extraction(self):
        from scripts import rc6_configured_promote_evidence as promote
        for label, mutation in (
            ("manifest", lambda f: f["trust"].update(release_sha256="9"*64)),
            ("lineage", lambda f: f["comparison"].update(behind_by=1)),
        ):
            with self.subTest(label=label):
                _, f = self.archive_fixture()
                mutation(f)
                with mock.patch.object(promote, "_extract_snapshot") as extract:
                    with self.assertRaises(ValueError): self.verify_archive(f)
                extract.assert_not_called()

    def test_archive_wrapper_rejects_link_source_and_invalid_budget(self):
        fixture, f = self.archive_fixture()
        path = fixture.root / "link.zip"
        path.symlink_to(f["archive_path"])
        actual = f["archive_path"]
        f["archive_path"] = path
        with self.assertRaisesRegex(ValueError, "ARCHIVE_SOURCE"):
            self.verify_archive(f)
        f["archive_path"] = actual
        for value in (True, 0, 1):
            with self.subTest(value=value):
                f["max_extracted_bytes"] = value
                with self.assertRaisesRegex(ValueError, "ARCHIVE_EXTRACTION_BUDGET"):
                    self.verify_archive(f)


    def acquisition_fixture(self):
        from scripts import rc6_dual_suite_plan as dual
        fixture, f = self.archive_fixture()
        prefix = "/repos/" + REPO
        pins = f["trust"]["topology"]
        candidate = f["expected"]["candidate_sha"]
        dispatch = pins["main_sha"]
        promotion = f["trust"]["promotion_main_sha"]
        run_path = prefix + f"/actions/runs/{f['expected']['run_id']}"
        attempt_path = run_path + "/attempts/1"

        def contents(path, raw):
            return {"type":"file", "path":path, "name":path.rsplit("/", 1)[-1],
                    "encoding":"base64", "size":len(raw),
                    "sha":hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
                    "content":base64.b64encode(raw).decode("ascii")}

        records = {
            prefix + "/git/ref/heads/main": f["main_ref"],
            prefix + "/git/commits/" + dispatch: f["commits"]["dispatch"],
            prefix + "/git/commits/" + candidate: f["commits"]["candidate"],
            prefix + "/git/commits/" + promotion: f["commits"]["promotion"],
            prefix + f"/actions/workflows/{pins['workflow_id']}": {
                "id":pins["workflow_id"], "state":"active", "name":dual.CONTROL_WORKFLOW_NAME,
                "path":dual.CONTROL_WORKFLOW},
            prefix + f"/contents/{dual.CONTROL_WORKFLOW}?ref={dispatch}": contents(
                dual.CONTROL_WORKFLOW, f["workflow_source"]),
            prefix + f"/contents/{dual.POLICY}?ref={candidate}": contents(
                dual.POLICY, json.dumps(f["plan"], sort_keys=True).encode()),
            prefix + f"/compare/{candidate}...{promotion}": f["comparison"],
            run_path:f["run"], attempt_path:f["attempt"],
            attempt_path + "/jobs?per_page=100": f["jobs"],
            run_path + "/artifacts?per_page=100": f["artifact_listing"],
            prefix + f"/actions/artifacts/{f['artifact']['id']}":f["artifact"],
        }

        class Client:
            def __init__(self):
                self.reads = []
                self.downloads = []
                self.raw = f["archive_path"].read_bytes()
                self.final_change = None
            def get_json(self, path):
                result = copy.deepcopy(records[path])
                if path in self.reads and self.final_change and self.final_change[0] == path:
                    self.final_change[1](result)
                self.reads.append(path)
                return result
            def download_zip_into(self, artifact_id, target, *, expected_size, max_bytes):
                self.downloads.append((artifact_id, expected_size, max_bytes))
                target.write(self.raw)

        client = Client()
        args = {k:f[k] for k in ("expected", "trust", "plan", "repository", "max_extracted_bytes")}
        args.update(client=client, max_archive_bytes=4*1024*1024)
        return fixture, f, records, client, args

    def test_configured_acquisition_uses_rest_once_and_same_snapshot_without_go(self):
        from scripts import rc6_configured_promote_evidence as promote
        fixture, f, records, client, args = self.acquisition_fixture()
        before = set(fixture.root.iterdir())
        real_zip = zipfile.ZipFile
        with mock.patch.object(promote, "_snapshot_archive", side_effect=AssertionError("recopy")):
            with mock.patch.object(promote.zipfile, "ZipFile", wraps=real_zip) as opened:
                result = promote.acquire_configured_promote_archive(**args)
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(set(fixture.root.iterdir()), before)
        self.assertEqual(client.downloads, [(f["artifact"]["id"], len(client.raw), args["max_archive_bytes"])])
        self.assertEqual(set(client.reads), set(records))
        self.assertTrue(all(client.reads.count(path) == 2 for path in records))
        self.assertTrue(client.reads[-1].endswith("/git/ref/heads/main"))
        self.assertEqual(result["status"], "CONFIGURED_PROMOTE_ARCHIVE_BYTES_MATCH_ONLY")
        self.assertTrue(result["archive_bytes_verified"])
        self.assertEqual(result["dispatch_main_sha"], f["trust"]["topology"]["main_sha"])
        self.assertNotEqual(result["dispatch_main_sha"], result["candidate_sha"])
        self.assertEqual(result["trusted_provenance"], "NO_VERIFICADO")
        for key in ("physical_custody_certified", "same_run_artifact_verified", "artifact_admission",
                    "release_authority", "runtime_authority", "automatic_go"):
            self.assertIs(result[key], False)

    def test_local_archive_snapshot_does_not_reopen_replaced_original(self):
        from scripts import rc6_configured_promote_evidence as promote
        _, f = self.archive_fixture()
        original = promote._snapshot_archive
        real_zip = zipfile.ZipFile
        def copy_and_replace(source, target, trust):
            observed = original(source, target, trust)
            source.unlink()
            source.write_bytes(b"REPLACED_UNTRUSTED")
            return observed
        with mock.patch.object(promote, "_snapshot_archive", side_effect=copy_and_replace):
            with mock.patch.object(promote.zipfile, "ZipFile", wraps=real_zip) as opened:
                result = self.verify_archive(f)
        self.assertEqual(opened.call_count, 1)
        self.assertTrue(result["archive_bytes_verified"])
        self.assertFalse(result["release_authority"])

    def test_configured_acquisition_rejects_rest_drift_and_no_authority(self):
        from scripts import rc6_configured_promote_evidence as promote
        cases = (
            ("/git/ref/heads/main", lambda d:d["object"].update(sha="9"*40)),
            ("/attempts/1", lambda d:d.update(run_attempt=2)),
            ("/attempts/1", lambda d:d.update(run_attempt=True)),
            ("/actions/runs/712", lambda d:d.update(run_attempt=2)),
            ("/jobs?per_page=100", lambda d:d.update(total_count=7)),
            ("/artifacts?per_page=100", lambda d:d.update(total_count=2)),
            ("/actions/artifacts/7102", lambda d:d.update(expired=True)),
        )
        for suffix, mutate in cases:
            with self.subTest(suffix=suffix):
                _, _, records, client, args = self.acquisition_fixture()
                path = next(p for p in records if p.endswith(suffix))
                client.final_change = path, mutate
                with self.assertRaisesRegex(ValueError, "REST_RACE"):
                    promote.acquire_configured_promote_archive(**args)
                self.assertEqual(len(client.downloads), 1)

    def test_configured_acquisition_rejects_bad_pins_before_download(self):
        from scripts import rc6_configured_promote_evidence as promote
        cases = (
            ("/actions/runs/712", lambda d:d.update(head_sha="c"*40)),
            ("/jobs?per_page=100", lambda d:d.update(total_count=7)),
            ("/artifacts?per_page=100", lambda d:d.update(total_count=2)),
            ("/actions/artifacts/7102", lambda d:d.update(expired=True)),
            ("/actions/workflows/18", lambda d:d.update(state="disabled_manually")),
        )
        for suffix, mutate in cases:
            with self.subTest(suffix=suffix):
                _, _, records, client, args = self.acquisition_fixture()
                path = next(p for p in records if p.endswith(suffix))
                mutate(records[path])
                with self.assertRaises(ValueError): promote.acquire_configured_promote_archive(**args)
                self.assertEqual(client.downloads, [])

    def test_configured_acquisition_measures_downloaded_bytes_not_client_claim(self):
        from scripts import rc6_configured_promote_evidence as promote
        for mutation in (lambda b:b[:-1], lambda b:b+b"x", lambda b:bytes([b[0]^1])+b[1:]):
            with self.subTest(mutation=mutation):
                _, _, _, client, args = self.acquisition_fixture()
                client.raw = mutation(client.raw)
                with self.assertRaisesRegex(ValueError, "ARCHIVE_(SIZE|DIGEST)"):
                    promote.acquire_configured_promote_archive(**args)

    def test_configured_acquisition_enforces_archive_budget_before_rest(self):
        from scripts import rc6_configured_promote_evidence as promote
        _, _, _, client, args = self.acquisition_fixture()
        args["max_archive_bytes"] = 1
        with self.assertRaisesRegex(ValueError, "ARCHIVE_DOWNLOAD_BUDGET"):
            promote.acquire_configured_promote_archive(**args)
        self.assertFalse(client.reads or client.downloads)


    def retention_fixture(self):
        fixture, f, records, client, args = self.acquisition_fixture()
        stage = fixture.root / "private-retention"
        stage.mkdir(mode=0o700)
        sentinel = stage / "unrelated.txt"
        sentinel.write_bytes(b"do not touch")
        args["staging_directory"] = stage
        return fixture, f, records, client, args, stage, sentinel

    def test_configured_retention_one_download_exact_bytes_no_authority(self):
        from scripts import rc6_configured_promote_evidence as promote
        _, f, records, client, args, stage, sentinel = self.retention_fixture()
        real_zip = zipfile.ZipFile
        original_download = client.download_zip_into
        def download(*a, **kw):
            # Unverified archive never exists in the caller-owned stage.
            self.assertEqual(list(stage.iterdir()), [sentinel])
            return original_download(*a, **kw)
        client.download_zip_into = download
        with mock.patch.object(promote, "_snapshot_archive", side_effect=AssertionError("recopy source")):
            with mock.patch.object(promote.zipfile, "ZipFile", wraps=real_zip) as opened:
                result = promote.retain_configured_promote_archive(**args)
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(client.downloads, [(f["artifact"]["id"], len(client.raw), args["max_archive_bytes"])])
        self.assertEqual(set(client.reads), set(records))
        self.assertTrue(all(client.reads.count(path) == 2 for path in records))
        self.assertTrue(client.reads[-1].endswith("/git/ref/heads/main"))
        self.assertEqual(result["status"], "CONFIGURED_PROMOTE_ARCHIVE_RETAINED_HOLD_ONLY")
        self.assertIs(result["archive_bytes_verified"], True)
        self.assertIs(result["retention_requires_revalidation"], True)
        receipt = result["retained_archive"]
        self.assertEqual(set(receipt), {"basename", "size_in_bytes", "digest", "release_sha256"})
        self.assertEqual(Path(receipt["basename"]).name, receipt["basename"])
        path = stage / receipt["basename"]
        self.assertEqual(path.read_bytes(), client.raw)
        self.assertEqual(path.stat().st_mode & 0o777, 0o400)
        self.assertEqual(path.stat().st_nlink, 1)
        self.assertEqual(receipt["size_in_bytes"], f["trust"]["artifact_size_bytes"])
        self.assertEqual(receipt["digest"], f["trust"]["artifact_digest"])
        self.assertEqual(receipt["release_sha256"], f["trust"]["release_sha256"])
        self.assertEqual(result["run_id"], f["expected"]["run_id"])
        self.assertEqual(result["run_attempt"], f["expected"]["run_attempt"])
        self.assertEqual(result["candidate_sha"], f["expected"]["candidate_sha"])
        self.assertEqual(result["source_tree"], f["expected"]["candidate_tree_sha"])
        self.assertEqual(result["trusted_provenance"], "NO_VERIFICADO")
        for key in ("physical_custody_certified", "same_run_artifact_verified", "artifact_admission",
                    "release_authority", "runtime_authority", "runtime_verified", "automatic_go"):
            self.assertIs(result[key], False)
        self.assertEqual(set(stage.iterdir()), {sentinel, path})
        self.assertEqual(sentinel.read_bytes(), b"do not touch")

    def test_configured_retention_rejects_unsafe_stage_before_rest(self):
        from scripts import rc6_configured_promote_evidence as promote
        for defect in ("missing", "symlink", "ancestor_symlink", "regular", "relative", "dotdot", "public", "group"):
            with self.subTest(defect=defect):
                fixture, _, _, client, args, stage, sentinel = self.retention_fixture()
                if defect == "missing": args["staging_directory"] = stage / "missing"
                elif defect == "symlink":
                    path = fixture.root / "link"; path.symlink_to(stage, target_is_directory=True)
                    args["staging_directory"] = path
                elif defect == "ancestor_symlink":
                    path = fixture.root / "parent-link"; path.symlink_to(fixture.root, target_is_directory=True)
                    args["staging_directory"] = path / stage.name
                elif defect == "regular": args["staging_directory"] = sentinel
                elif defect == "relative": args["staging_directory"] = Path(stage.name)
                elif defect == "dotdot": args["staging_directory"] = stage / ".." / stage.name
                elif defect == "public": stage.chmod(0o755)
                elif defect == "group": stage.chmod(0o770)
                with self.assertRaisesRegex(ValueError, "STAGING_"):
                    promote.retain_configured_promote_archive(**args)
                self.assertFalse(client.reads or client.downloads)
                self.assertEqual(set(stage.iterdir()), {sentinel})
                self.assertEqual(sentinel.read_bytes(), b"do not touch")

    def test_configured_retention_never_keeps_archive_on_bad_pins_bytes_or_rest_race(self):
        from scripts import rc6_configured_promote_evidence as promote
        for defect in ("outer_digest", "release_pin", "main_ref", "artifact_race", "budget",
                       "run_id", "run_attempt", "candidate_sha", "candidate_tree", "promotion_tree",
                       "artifact_id", "artifact_size", "workflow_pin", "plan_pin",
                       "trust_mutation", "expected_mutation", "plan_mutation"):
            with self.subTest(defect=defect):
                _, f, records, client, args, stage, sentinel = self.retention_fixture()
                if defect == "outer_digest": client.raw = bytes([client.raw[0] ^ 1]) + client.raw[1:]
                elif defect == "release_pin": args["trust"]["release_sha256"] = "d"*64
                elif defect == "main_ref":
                    next(records[p] for p in records if p.endswith("/git/ref/heads/main"))["object"]["sha"] = "d"*40
                elif defect == "artifact_race":
                    path = next(p for p in records if p.endswith("/actions/artifacts/7102"))
                    client.final_change = path, lambda row: row.update(expired=True)
                elif defect == "budget": args["max_archive_bytes"] = 1
                elif defect == "run_id": args["expected"]["run_id"] += 1
                elif defect == "run_attempt": args["expected"]["run_attempt"] = 2
                elif defect == "candidate_sha": args["expected"]["candidate_sha"] = "d"*40
                elif defect == "candidate_tree": args["expected"]["candidate_tree_sha"] = "d"*40
                elif defect == "promotion_tree": args["trust"]["promotion_main_tree_sha"] = "d"*40
                elif defect == "artifact_id": args["trust"]["artifact_id"] += 1
                elif defect == "artifact_size": args["trust"]["artifact_size_bytes"] += 1
                elif defect == "workflow_pin": args["trust"]["topology"]["workflow_sha256"] = "d"*64
                elif defect == "plan_pin": args["trust"]["topology"]["plan_sha256"] = "d"*64
                elif defect in ("trust_mutation", "expected_mutation", "plan_mutation"):
                    old = client.download_zip_into
                    def mutate(*a, **kw):
                        if defect == "trust_mutation": args["trust"]["release_sha256"] = "d"*64
                        elif defect == "expected_mutation": args["expected"]["run_attempt"] = 2
                        elif defect == "plan_mutation": args["plan"]["automatic_go"] = True
                        return old(*a, **kw)
                    client.download_zip_into = mutate
                with self.assertRaises(ValueError):
                    promote.retain_configured_promote_archive(**args)
                self.assertEqual(set(stage.iterdir()), {sentinel})
                if defect in {"main_ref", "budget", "run_id", "run_attempt", "candidate_sha",
                              "candidate_tree", "promotion_tree", "artifact_id", "artifact_size",
                              "workflow_pin", "plan_pin"}:
                    self.assertEqual(client.downloads, [])
                self.assertEqual(sentinel.read_bytes(), b"do not touch")

    def test_configured_retention_remeasures_exact_stage_after_last_rest(self):
        from scripts import rc6_configured_promote_evidence as promote
        _, _, records, client, args, stage, sentinel = self.retention_fixture()
        def tamper(row):
            retained, = set(stage.iterdir()) - {sentinel}
            raw = retained.read_bytes()
            retained.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
        path = next(p for p in records if p.endswith("/git/ref/heads/main"))
        client.final_change = path, tamper
        with self.assertRaisesRegex(ValueError, "ARCHIVE_DIGEST"):
            promote.retain_configured_promote_archive(**args)
        self.assertEqual(set(stage.iterdir()), {sentinel})

    def test_configured_retention_detects_stage_path_replacement_and_keeps_foreign_entry(self):
        from scripts import rc6_configured_promote_evidence as promote
        fixture, _, records, client, args, stage, sentinel = self.retention_fixture()
        renamed = fixture.root / "previous-stage"
        def replace(row):
            stage.rename(renamed)
            stage.mkdir(mode=0o700)
            (stage / "foreign.txt").write_bytes(b"foreign stage, untouched")
        path = next(p for p in records if p.endswith("/git/ref/heads/main"))
        client.final_change = path, replace
        with self.assertRaisesRegex(ValueError, "STAGING_"):
            promote.retain_configured_promote_archive(**args)
        self.assertEqual({p.name for p in renamed.iterdir()}, {sentinel.name})
        self.assertEqual((renamed / sentinel.name).read_bytes(), b"do not touch")
        self.assertEqual({p.name for p in stage.iterdir()}, {"foreign.txt"})
        self.assertEqual((stage / "foreign.txt").read_bytes(), b"foreign stage, untouched")

    def test_configured_retention_detects_file_substitution_without_deleting_unrelated(self):
        from scripts import rc6_configured_promote_evidence as promote
        fixture, _, records, client, args, stage, sentinel = self.retention_fixture()
        swapped = []
        moved = fixture.root / "foreign-moved.zip"
        def replace(row):
            target, = set(stage.iterdir()) - {sentinel}
            target.rename(moved)
            target.write_bytes(b"unrelated replacement")
            swapped.append(target)
        path = next(p for p in records if p.endswith("/git/ref/heads/main"))
        client.final_change = path, replace
        with self.assertRaisesRegex(ValueError, "STAGING_"):
            promote.retain_configured_promote_archive(**args)
        self.assertEqual(set(stage.iterdir()), {sentinel, swapped[0]})
        self.assertEqual(swapped[0].read_bytes(), b"unrelated replacement")
        # The helper cannot seize a file deliberately moved by its same-UID
        # caller. No successful retention is returned and no unrelated path is
        # cleaned; custody/physical immutability are never asserted.
        self.assertEqual(moved.read_bytes(), client.raw)

    def test_configured_retention_exclusive_creation_and_seal_error(self):
        from scripts import rc6_configured_promote_evidence as promote
        _, f, _, client, args, stage, sentinel = self.retention_fixture()
        basename = f"rc6-configured-promote-held-{f['expected']['run_id']}-{f['trust']['artifact_id']}-" + "ab"*16 + ".zip"
        collision = stage / basename
        collision.write_bytes(b"existing user file")
        with mock.patch.object(promote.os, "urandom", return_value=b"\xab"*16):
            with self.assertRaisesRegex(ValueError, "STAGING_"):
                promote.retain_configured_promote_archive(**args)
        self.assertEqual(collision.read_bytes(), b"existing user file")
        self.assertEqual(set(stage.iterdir()), {sentinel, collision})
        # Separate fresh transaction: failure to seal is HOLD and cleans only
        # the file it created.
        _, _, _, _, args, stage, sentinel = self.retention_fixture()
        with mock.patch.object(promote.os, "fchmod", side_effect=OSError("synthetic")):
            with self.assertRaises(ValueError):
                promote.retain_configured_promote_archive(**args)
        self.assertEqual(set(stage.iterdir()), {sentinel})


    def test_configured_retention_mutation_during_readonly_seal_cannot_pass(self):
        from scripts import rc6_configured_promote_evidence as promote
        _, _, _, client, args, stage, sentinel = self.retention_fixture()
        actual_chmod = promote.os.fchmod
        def change_during_seal(fd, mode):
            actual_chmod(fd, mode)
            # Caller-owned writeable FD remains writeable after chmod; model
            # the exact same-size race before the final handoff measurement.
            promote.os.pwrite(fd, bytes([client.raw[0] ^ 1]), 0)
        with mock.patch.object(promote.os, "fchmod", side_effect=change_during_seal):
            with self.assertRaisesRegex(ValueError, "ARCHIVE_DIGEST"):
                promote.retain_configured_promote_archive(**args)
        self.assertEqual(set(stage.iterdir()), {sentinel})


class R163StreamingTransportTests(unittest.TestCase):
    def run_transport(self, data, *, expected, max_bytes=100, redirect=None):
        from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
        client = GitHubReadOnlyREST("fake-unit-test-token")
        response = io.BytesIO(data)
        response.status = 200
        target = io.BytesIO()
        calls = []
        def open_request(request, timeout):
            calls.append(request)
            if redirect and len(calls) == 1:
                raise urllib.error.HTTPError(request.full_url, 302, "redirect",
                                             {"Location":redirect}, None)
            return response
        with mock.patch.object(client._opener, "open", side_effect=open_request):
            client.download_zip_into(7102, target, expected_size=expected, max_bytes=max_bytes)
        return calls, target.getvalue()

    def test_stream_direct_and_redirect_without_bearer_forwarding(self):
        for location in (None, "https://objects.githubusercontent.com/opaque?sig=fake"):
            with self.subTest(location=location):
                calls, raw = self.run_transport(b"abcdef", expected=6, redirect=location)
                self.assertEqual(raw, b"abcdef")
                self.assertEqual(len(calls), 2 if location else 1)
                self.assertEqual(calls[0].get_header("Authorization"), "Bearer fake-unit-test-token")
                if location:
                    self.assertEqual(calls[1].full_url, location)
                    self.assertIsNone(calls[1].get_header("Authorization"))

    def test_stream_truncated_oversized_or_unsafe_redirect_blocks(self):
        for kwargs in (
            {"data":b"abc", "expected":4},
            {"data":b"abcd", "expected":3},
            {"data":b"abcd", "expected":4, "max_bytes":3},
            {"data":b"abcd", "expected":4,"redirect":"https://evil.example/path"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.run_transport(**kwargs)


    def test_stream_never_reuses_nonempty_target_even_at_offset_zero(self):
        from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
        client = GitHubReadOnlyREST("fake-unit-test-token")
        target = io.BytesIO(b"previous")
        response = io.BytesIO(b"new")
        response.status = 200
        with mock.patch.object(client._opener, "open", return_value=response) as opened:
            with self.assertRaisesRegex(ValueError, "STREAM_TARGET"):
                client.download_zip_into(7102, target, expected_size=3, max_bytes=9)
            opened.assert_not_called()

    def test_large_stream_reads_bounded_chunks_never_get_zip(self):
        from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
        client = GitHubReadOnlyREST("fake-unit-test-token")
        data = b"x" * (3*1024*1024+13)
        class Response(io.BytesIO):
            status = 200
            calls = []
            def read(self, size=-1):
                self.calls.append(size)
                return super().read(size)
        response = Response(data)
        target = io.BytesIO()
        with mock.patch.object(client._opener, "open", return_value=response):
            with mock.patch.object(client, "get_zip", side_effect=AssertionError("RAM path")):
                client.download_zip_into(7102, target, expected_size=len(data), max_bytes=len(data))
        self.assertEqual(target.getvalue(), data)
        self.assertGreater(len(response.calls), 3)
        self.assertTrue(all(0 < size <= 1024*1024 for size in response.calls))


if __name__ == "__main__":
    unittest.main()
