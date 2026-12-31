"""UNAPPROVED StageQ additive V3 catalog test; historical pin unchanged."""
import json
from pathlib import Path
import subprocess
import unittest
from scripts import rc6_main_transition_guard as g

class CurrentProjectionSuccessorTests(unittest.TestCase):
    def test_actual_worktree_catalog_and_hold_stage(self):
        import yaml
        root = Path(__file__).resolve().parents[1]
        paths = set(subprocess.check_output(["git", "ls-files", ".github/workflows"], cwd=root,
                                            text=True).splitlines())
        if not (root / "entrypoint.py").is_file():
            self.assertEqual(paths, set(g.WORKFLOW_CATALOG["base"]))
            for path, (pin, jobs) in g.WORKFLOW_CATALOG["base"].items():
                raw = (root / path).read_bytes()
                self.assertEqual(g.git_blob_sha(raw), pin, path)
                g.validate_workflow(raw, jobs, path)
            return
        policy = yaml.safe_load((root / g.POLICY_PATH).read_text())["deployment"]
        # The original bridge admission fixture still checks 36 exact paths;
        # the later compaction and explicit managed revision are separately
        # reviewed. A mere policy flip remains denied by source authority.
        from scripts import rc6_workflow_authority_guard as authority
        manifest = json.loads((root / "ops/policy/retired-workflows.json").read_text())
        managed = authority.MANAGED_REVISION in manifest
        expected_stage = "CONFIGURED_MAIN" if managed else "SOURCE_BRIDGE_HOLD"
        self.assertEqual(policy["release_authority_state"], expected_stage)
        self.assertEqual(policy["canonical_release_ref"], "main" if managed else None)
        self.assertEqual(policy.get("release_provenance_mode"), "GITHUB_MANAGED_V1" if managed else None)
        if "post_bridge_compaction" in manifest:
            receipt = authority.verify(root)
            self.assertEqual(receipt["stage"], expected_stage)
            if managed:
                self.assertEqual(receipt["configured_ref"], "main")
                self.assertEqual(receipt["provenance_mode"], "GITHUB_MANAGED_V1")
                self.assertEqual(receipt["scope"], "SOURCE_ONLY")
                self.assertFalse(receipt["release_admission"])
                self.assertEqual(receipt["runtime"], "NO_VERIFICADO")
            # The distinct access inspection replaces, never adds to, the
            # consumed preclaim coordinate. Historical HOLD remains 15.
            preclaim = authority.PRECLAIM_REVISION in manifest
            access = authority.ACCESS_REVISION in manifest
            if preclaim:
                self.assertTrue(managed)
                self.assertTrue(access)
                self.assertEqual(manifest[authority.PRECLAIM_REVISION]["workflow"],
                                 authority.PRECLAIM_WORKFLOW_PATH)
                self.assertNotIn(authority.PRECLAIM_WORKFLOW_PATH, paths)
                self.assertEqual(manifest[authority.ACCESS_REVISION]["workflow"],
                                 ".github/workflows/" + authority.ACCESS_NAME)
            retired = authority.ACCESS_RETIREMENT in manifest
            if access:
                self.assertTrue(retired)
                self.assertNotIn(authority.ACCESS_WORKFLOW_PATH, paths)
            diagnostic = {authority.ACCESS_NAME} if access and not retired else set()
            fci = authority.FCI_NAMESPACE_REVISION in manifest
            if fci:
                self.assertTrue(managed)
                self.assertEqual(authority.FCI_NAMESPACE_WORKFLOW, "rc6-fci-namespace-diagnostic.yml")
                diagnostic.add(authority.FCI_NAMESPACE_WORKFLOW)
            else:
                self.assertNotIn(".github/workflows/rc6-fci-namespace-diagnostic.yml", paths)
            fci_v2 = authority.FCI_NAMESPACE_V2_REVISION in manifest
            if fci_v2:
                self.assertTrue(managed and fci)
                self.assertEqual(authority.FCI_NAMESPACE_V2_WORKFLOW, "rc6-fci-namespace-diagnostic-v2.yml")
                diagnostic.add(authority.FCI_NAMESPACE_V2_WORKFLOW)
            else:
                self.assertNotIn(".github/workflows/rc6-fci-namespace-diagnostic-v2.yml", paths)
            broad = authority.CURRENT_METADATA_BROAD_REVISION in manifest
            if broad:
                self.assertTrue(managed and fci_v2)
                self.assertEqual(authority.CURRENT_METADATA_BROAD_WORKFLOW, "rc6-current-metadata-broad-diagnostic.yml")
                diagnostic.add(authority.CURRENT_METADATA_BROAD_WORKFLOW)
            else:
                self.assertNotIn(".github/workflows/rc6-current-metadata-broad-diagnostic.yml", paths)
            promote6 = authority.FCI_PROMOTE6_NAMESPACE_REVISION in manifest
            if promote6:
                self.assertTrue(managed and fci_v2 and broad)
                from scripts import rc6_fci_promote6_namespace_authority as promote6_authority
                self.assertEqual(promote6_authority.FILENAME, "rc6-fci-promote6-namespace-diagnostic.yml")
                diagnostic.add(promote6_authority.FILENAME)
            else:
                self.assertNotIn(".github/workflows/rc6-fci-promote6-namespace-diagnostic.yml", paths)
            ancestor = authority.ANCESTOR_METADATA_REVISION in manifest
            if ancestor:
                self.assertTrue(managed and fci_v2 and broad and promote6)
                self.assertEqual(authority.ancestor_metadata_authority.FILENAME, "rc6-ancestor-metadata-diagnostic.yml")
                diagnostic.add(authority.ancestor_metadata_authority.FILENAME)
                self.assertIn(authority.ancestor_metadata_authority.WORKFLOW, paths)
            else:
                self.assertNotIn(".github/workflows/rc6-ancestor-metadata-diagnostic.yml", paths)
            pre_repair = authority.ANCESTOR_PRE_REPAIR_REVISION in manifest
            if pre_repair:
                self.assertTrue(managed and ancestor and promote6 and broad and fci_v2 and fci)
                self.assertEqual(authority.ancestor_pre_repair_authority.FILENAME, "rc6-ancestor-pre-repair-proof.yml")
                diagnostic.add(authority.ancestor_pre_repair_authority.FILENAME)
                self.assertIn(authority.ancestor_pre_repair_authority.WORKFLOW, paths)
            else:
                self.assertNotIn(".github/workflows/rc6-ancestor-pre-repair-proof.yml", paths)
            pre_repair_v2 = authority.ANCESTOR_PRE_REPAIR_V2_REVISION in manifest
            if pre_repair_v2:
                self.assertTrue(managed and pre_repair)
                self.assertEqual(authority.ancestor_pre_repair_authority_v2.FILENAME, "rc6-ancestor-pre-repair-proof-v2.yml")
                diagnostic.add(authority.ancestor_pre_repair_authority_v2.FILENAME)
                self.assertIn(authority.ancestor_pre_repair_authority_v2.WORKFLOW, paths)
            else:
                self.assertNotIn(".github/workflows/rc6-ancestor-pre-repair-proof-v2.yml", paths)
            # The previously sealed diagnostics remain exact. V3 is one
            # additive pinned source role, never selector/admission evidence.
            boundary_v3 = authority.ANCESTOR_BOUNDARY_V3_REVISION in manifest
            if boundary_v3:
                self.assertTrue(managed and pre_repair_v2)
                self.assertIn(authority.ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION, manifest)
                self.assertEqual(authority.ancestor_boundary_v3.FILENAME,
                                 "rc6-ancestor-boundary-metadata-v3.yml")
                self.assertIn(authority.ancestor_boundary_v3.WORKFLOW, paths)
                self.assertIs(receipt["ancestor_boundary_v3_source_custody"], True)
                self.assertIs(receipt["ancestor_boundary_v3_selector_admitted"], False)
                self.assertEqual(receipt["ancestor_boundary_v3_selector_state"],
                                 authority.ancestor_boundary_v3_custody.SELECTOR_STATE)
                diagnostic.add(authority.ancestor_boundary_v3.FILENAME)
            else:
                self.assertNotIn(authority.ancestor_boundary_v3.WORKFLOW, paths)
            self.assertEqual(receipt["catalog_size"], 15 + len(diagnostic))
            self.assertEqual(receipt["compacted"], 29)
            self.assertEqual(len(authority.COMPACT_CATALOG), 7)
            # Historical names remain pinned in COMPACT_CATALOG. Assert the
            # independently reviewed effective coordinates, not that the
            # historical catalogue has been rewritten to match the worktree.
            migration = {
                "porota-deploy-v2-promote.yml": ("porota-deploy-v2-promote-production.yml", 367852515),
                "porota-rootless-host.yml": ("porota-rootless-host-production.yml", 418814242),
                "rc6-paper-rearm.yml": ("rc6-paper-rearm-production.yml", 401188487),
            }
            self.assertEqual(authority.PRODUCTION_PATH_MIGRATION, migration)
            self.assertTrue(set(migration) <= set(authority.COMPACT_CATALOG))
            effective = (set(authority.COMPACT_CATALOG) - set(migration)) | {
                target for target, _ in migration.values()} | {
                    authority.SECURITY_METADATA_NAME, authority.CONTROL_CANARY_NAME,
                    "rc6-security-local-provider-binding-readonly.yml", authority.NEW_KEY_PROBE_NAME, authority.DIRECT_NAMESPACE_NAME} | set(authority.ATTESTED_KEY_CATALOG) | diagnostic
            self.assertEqual(len(effective), 15 + len(diagnostic))
            self.assertEqual(paths, {".github/workflows/" + name for name in effective})
            self.assertFalse(paths & {".github/workflows/" + name for name in migration})
            self.assertEqual(receipt["remote_exclusivity"], "NO_VERIFICADO")
            self.assertFalse(receipt["automatic_go"])
            return
        selected = {path: jobs for rows in g.WORKFLOW_CATALOG.values()
                    for path, (_, jobs) in rows.items() if any(v[0] != "NOT_SELECTED" for v in jobs.values())}
        self.assertEqual(paths, set(selected))
        holds = 0
        for path, jobs in selected.items():
            raw = (root / path).read_bytes()
            g.validate_workflow(raw, jobs, path)
            g.validate_bridge_event_authority(path, raw)
            if path in g.BRIDGE_DORMANT_DIAGNOSTICS:
                transformed_doc = yaml.safe_load(raw)
                events = transformed_doc[True]
                self.assertIn("workflow_dispatch", events)
                self.assertLessEqual(set(events), {"workflow_dispatch", "schedule"})
                self.assertFalse(set(events) & {"pull_request", "push"}, path)
                pin = g.WORKFLOW_CATALOG["base"][path][0]
                history = os.environ.get("RC6_CONTROL_HISTORICAL_ROOT")
                original = ((Path(history) / path).read_bytes() if history else
                            subprocess.check_output(["git", "cat-file", "blob", pin], cwd=root))
                self.assertEqual(g.git_blob_sha(original), pin, path)
                original_doc = yaml.safe_load(original)
                self.assertEqual(events, {event: config for event, config in
                                           original_doc[True].items()
                                           if event not in {"pull_request", "push"}}, path)
                # Independently compare entire YAML documents after removing
                # only the reviewed event keys and replacing job-level if.
                original_doc[True] = events
                for name in jobs:
                    original_doc["jobs"][name]["if"] = False
                self.assertEqual(original_doc, transformed_doc, path)
            for job, (disposition, _, _) in jobs.items():
                if g.workflow_job_is_held(path, disposition):
                    self.assertTrue(g.literal_job_hold(raw, job), (path, job))
                    holds += 1
        self.assertEqual(holds, 66)
        self.assertEqual(len(selected), 36)
        watchdog = yaml.safe_load((root / g.WATCHDOG).read_text())
        self.assertEqual(watchdog["permissions"]["issues"], "read")
        self.assertEqual(watchdog["jobs"]["check-and-report"]["env"]["NOTIFY_REQUESTED"], "false")

