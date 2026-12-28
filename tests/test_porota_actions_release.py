import copy
import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
import warnings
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
        from scripts import porota_actions_release
        for label, mutation in (
            ("manifest", lambda f: f["trust"].update(release_sha256="9"*64)),
            ("lineage", lambda f: f["comparison"].update(behind_by=1)),
        ):
            with self.subTest(label=label):
                _, f = self.archive_fixture()
                mutation(f)
                with mock.patch.object(porota_actions_release, "extract_artifact") as extract:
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


if __name__ == "__main__":
    unittest.main()
