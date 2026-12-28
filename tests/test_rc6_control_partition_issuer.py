"""Source-only issuer content proof; all node IDs and JUnit are synthetic."""

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from xml.etree import ElementTree as ET

from scripts import rc6_ci_pytest_identity as identity
from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_partition_issuer as issuer
from scripts import rc6_dual_suite_plan as dual


CURRENT = "tests/test_current.py"
HISTORY = "tests/test_history.py"
SECOND = "tests/test_second.py"
MOVED = CURRENT + "::test_moved"
WHOLE = HISTORY + "::test_whole"
HISTORY_NODES = [MOVED, WHOLE]
CURRENT_NODES = [CURRENT + "::test_keep[uno]", CURRENT + "::test_keep[dos]", SECOND + "::test_other"]


class TestProposedControlIssuer(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.plan = {
            "schema": "rc6.dual-suite-plan.v4", "state": "SOURCE_BRIDGE_HOLD_PROPOSAL",
            "historical_commit": dual.HISTORY, "historical_tree": dual.HISTORY_TREE,
            "release_receipt_trust": "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER",
            "application_partition_activated": False, "automatic_go": False,
            "future_control": {
                "current_modules": [CURRENT, SECOND],
                "historical_modules": [HISTORY],
                "historical_exact_nodes": [MOVED],
                "historical_whole_module_nodes": [WHOLE],
            },
        }
        self.expected = {
            "repository": dual.REPO, "workflow_path": dual.CONTROL_WORKFLOW,
            "candidate_sha": "a" * 40, "candidate_tree_sha": "b" * 40,
            "run_id": 712, "run_attempt": 3,
        }
        self.anchor = {}
        self.observed = {}
        self.bind("HISTORICAL", HISTORY_NODES)
        self.bind("CURRENT", CURRENT_NODES)

    def manifest(self, phase, nodeids):
        historical = phase == "HISTORICAL"
        return shards.manifest(dual.HISTORY if historical else self.expected["candidate_sha"],
                               dual.HISTORY_TREE if historical else self.expected["candidate_tree_sha"],
                               nodeids)

    def xml(self, phase, nodeids, *, status=None, aggregate_extra=0, aggregate_errors="0"):
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", tests=str(len(nodeids) + aggregate_extra),
                              failures="0", errors=aggregate_errors, skipped="0")
        for nodeid in nodeids:
            case = ET.SubElement(suite, "testcase", name="synthetic-case")
            p = ET.SubElement(case, "properties")
            ET.SubElement(p, "property", name=identity.PROPERTY, value=identity.nodeid_digest(nodeid))
            if status:
                ET.SubElement(case, status)
        path = self.root / (phase + ".xml")
        raw = ET.tostring(root, encoding="utf-8")
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()

    def bind(self, phase, nodeids, **xml_options):
        manifest = self.manifest(phase, nodeids)
        path, digest = self.xml(phase, nodeids, **xml_options)
        self.anchor[phase] = {"collected_manifest": copy.deepcopy(manifest), "junit_sha256": digest}
        self.observed[phase] = {"collected_manifest": copy.deepcopy(manifest),
                                "executed_manifest": copy.deepcopy(manifest),
                                "junit_file": path, "pytest_exit_code": 0}

    def propose(self, **options):
        return issuer.propose_control_receipt(**{
            "plan": self.plan, "expected": self.expected,
            "trusted_plan_sha256": dual.canonical_digest(self.plan),
            "anchors": self.anchor, "observed": self.observed, **options})

    def test_exact_matching_proof_yields_shape_only_no_authority_or_raw_nodes(self):
        # Pytest may count successful unittest subtests in the XML aggregate.
        # The proof denominator remains the unique collected node IDs.
        self.bind("CURRENT", CURRENT_NODES, aggregate_extra=18)
        result = self.propose()
        self.assertEqual(result["status"], "PROPOSED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY")
        self.assertEqual(result["trusted_provenance"], "NO_VERIFICADO")
        for flag in ("physical_custody_certified", "release_authority", "artifact_admission",
                     "runtime_authority", "application_exclusions_activated", "automatic_go"):
            self.assertIs(result[flag], False)
        receipt = result["receipt"]
        self.assertEqual(dual.validate_receipt_shape(self.plan, receipt, self.expected)["status"],
                         "RECEIPT_SHAPE_MATCH_ONLY")
        self.assertEqual([p["collected"] for p in receipt["partitions"]], [2, 3])
        for phase, nodes, partition in zip(("HISTORICAL", "CURRENT"),
                                           (HISTORY_NODES, CURRENT_NODES), receipt["partitions"]):
            self.assertEqual(partition["scope_sha256"], dual._scope_digest(self.plan, phase))
            self.assertEqual(partition["executed_nodeids_sha256"], dual.canonical_digest(sorted(nodes)))
            self.assertEqual(partition["collected_nodeids_sha256"], partition["executed_nodeids_sha256"])
        self.assertNotIn("test_keep", json.dumps(result))
        self.assertNotIn("synthetic-case", json.dumps(result))

    def test_shared_scope_consumer_does_not_call_issuer_and_preserves_error_contract(self):
        receipt = self.propose()["receipt"]
        # A plan-owned shape consumer must not rely on the issuer module
        # even indirectly. The previously introduced reverse import violated
        # this boundary and created a new static architectural cycle.
        with mock.patch.object(issuer, "_scope", side_effect=AssertionError("reverse dependency")):
            self.assertEqual(dual.validate_receipt_shape(self.plan, receipt, self.expected)["status"],
                             "RECEIPT_SHAPE_MATCH_ONLY")
        for changed, issuer_code in (
            ({"current_modules": [CURRENT, CURRENT]}, "CONTROL_ISSUER_SCOPE_UNVERIFIED"),
            ({"historical_exact_nodes": [WHOLE]}, "CONTROL_ISSUER_SCOPE_UNVERIFIED"),
            ({"historical_exact_nodes": [CURRENT + "::not-an-identifier"]}, "CONTROL_ISSUER_NODE_SCOPE_UNVERIFIED"),
        ):
            with self.subTest(keys=list(changed)):
                bad = {**self.plan, "future_control": {**self.plan["future_control"], **changed}}
                pin = dual.canonical_digest(bad)
                with self.assertRaisesRegex(issuer.IssuerHold, "^" + issuer_code + "$"):
                    issuer._scope(bad, pin)
                sealed = {**receipt, "plan_sha256": pin}
                with self.assertRaisesRegex(dual.PartitionHold, "^DUAL_SUITE_RECEIPT_SCOPE_UNVERIFIED$"):
                    dual.validate_receipt_shape(bad, sealed, self.expected)

    def test_actual_plan_scope_with_synthetic_witnesses(self):
        # This tests compatibility with the reviewed plan format, not actual
        # collection or node coverage of the real historical/current suites.
        root = Path(__file__).resolve().parents[1]
        self.plan = json.loads((root / dual.POLICY).read_bytes())
        future = self.plan["future_control"]
        current = [x + "::test_synthetic_witness" for x in future["current_modules"]]
        historical = [x + "::test_synthetic_witness" for x in future["historical_modules"]]
        historical += future["historical_exact_nodes"] + future["historical_whole_module_nodes"]
        self.bind("HISTORICAL", historical)
        self.bind("CURRENT", current)
        result = self.propose()
        self.assertEqual(result["receipt"]["partitions"][0]["collected"], len(historical))
        self.assertEqual(result["receipt"]["partitions"][1]["collected"], len(current))
        self.assertFalse(result["release_authority"])

    def test_wrong_scope_even_when_both_manifests_and_junit_match(self):
        cases = [
            ("CURRENT", CURRENT_NODES[:-1]),  # omitted whole required module
            ("CURRENT", CURRENT_NODES + [MOVED]),
            ("CURRENT", CURRENT_NODES + [MOVED + "[variant]"]),
            ("CURRENT", CURRENT_NODES + [WHOLE]),
            ("CURRENT", CURRENT_NODES + ["tests/test_stranger.py::test_case"]),
            ("HISTORICAL", HISTORY_NODES[1:]),  # omitted moved exact node
            ("HISTORICAL", [MOVED, HISTORY + "::test_other"]),  # omitted whole explicit node
            ("HISTORICAL", HISTORY_NODES + [CURRENT + "::test_keep"]),
            ("HISTORICAL", HISTORY_NODES + [MOVED + "[variant]"]),
        ]
        for phase, nodes in cases:
            with self.subTest(phase=phase, nodes=nodes):
                self.bind("HISTORICAL", HISTORY_NODES)
                self.bind("CURRENT", CURRENT_NODES)
                self.bind(phase, nodes)
                with self.assertRaises(issuer.IssuerHold):
                    self.propose()

    def test_wrong_source_tree_missing_or_extra_nodes_and_duplicate_manifest(self):
        extra = CURRENT_NODES + [CURRENT + "::test_extra"]
        corrupt = [
            shards.manifest("c" * 40, self.expected["candidate_tree_sha"], CURRENT_NODES),
            shards.manifest(self.expected["candidate_sha"], "d" * 40, CURRENT_NODES),
            self.manifest("CURRENT", CURRENT_NODES[1:]),
            self.manifest("CURRENT", extra),
        ]
        d = copy.deepcopy(self.observed["CURRENT"]["executed_manifest"])
        d["nodeids"].append(d["nodeids"][0])
        d["discovered"] += 1
        corrupt.append(d)
        for changed in corrupt:
            with self.subTest(kind=changed["collection_sha256"]):
                self.bind("CURRENT", CURRENT_NODES)
                self.observed["CURRENT"]["executed_manifest"] = changed
                with self.assertRaises(issuer.IssuerHold):
                    self.propose()
        # Matching claims from the producer cannot substitute for the anchor.
        self.bind("CURRENT", CURRENT_NODES)
        wrong = self.manifest("CURRENT", extra)
        self.observed["CURRENT"]["collected_manifest"] = wrong
        self.observed["CURRENT"]["executed_manifest"] = wrong
        path, _ = self.xml("CURRENT", extra)
        self.observed["CURRENT"]["junit_file"] = path
        with self.assertRaises(issuer.IssuerHold):
            self.propose()

    def test_junit_missing_duplicate_failure_skip_and_forged_counts(self):
        for status in ("failure", "error", "skipped"):
            with self.subTest(status=status):
                self.bind("CURRENT", CURRENT_NODES, status=status)
                with self.assertRaises(issuer.IssuerHold):
                    self.propose()
        for nodes in (CURRENT_NODES[1:], CURRENT_NODES + CURRENT_NODES[:1]):
            with self.subTest(nodes=nodes):
                self.bind("CURRENT", CURRENT_NODES)
                path, digest = self.xml("CURRENT", nodes)
                self.anchor["CURRENT"]["junit_sha256"] = digest
                with self.assertRaises(issuer.IssuerHold):
                    self.propose()
        self.bind("CURRENT", CURRENT_NODES, aggregate_extra=-1)
        with self.assertRaises(issuer.IssuerHold):
            self.propose()
        # Contradictory aggregate counters cannot hide behind zero failure tags.
        self.bind("CURRENT", CURRENT_NODES, aggregate_errors="1")
        with self.assertRaises(issuer.IssuerHold):
            self.propose()

    def test_wrong_digest_exit_and_missing_junit_fail_closed(self):
        for code in (True, 1, 2, 5):
            self.bind("CURRENT", CURRENT_NODES)
            self.observed["CURRENT"]["pytest_exit_code"] = code
            with self.assertRaises(issuer.IssuerHold):
                self.propose()
        self.bind("CURRENT", CURRENT_NODES)
        self.anchor["CURRENT"]["junit_sha256"] = "f" * 64
        with self.assertRaises(issuer.IssuerHold):
            self.propose()
        self.bind("CURRENT", CURRENT_NODES)
        self.observed["CURRENT"]["junit_file"].unlink()
        with self.assertRaises(issuer.IssuerHold):
            self.propose()

    def test_malformed_plan_scope_and_expected_bindings(self):
        for plan_changes in (
            {"historical_commit": "c" * 40}, {"automatic_go": True},
            {"application_partition_activated": True},
            {"future_control": {**self.plan["future_control"], "current_modules": [CURRENT, CURRENT]}},
            {"future_control": {**self.plan["future_control"], "historical_exact_nodes": [WHOLE]}},
        ):
            bad = {**self.plan, **plan_changes}
            with self.subTest(keys=list(plan_changes)):
                with self.assertRaises(issuer.IssuerHold):
                    self.propose(plan=bad, trusted_plan_sha256=dual.canonical_digest(bad))
        for bad in ({**self.expected, "run_id": True},
                    {**self.expected, "candidate_sha": "0" * 40},
                    {**self.expected, "candidate_sha": dual.HISTORY},
                    {**self.expected, "candidate_tree_sha": dual.HISTORY_TREE},
                    {**self.expected, "workflow_path": "arbitrary"},
                    {**self.expected, "unexpected": 1}):
            with self.assertRaises(issuer.IssuerHold):
                self.propose(expected=bad)
        with self.assertRaises(issuer.IssuerHold):
            self.propose(trusted_plan_sha256="f" * 64)

    def test_missing_extra_or_reused_phase_and_strict_anchor_observation_keys(self):
        for anchors in ({"HISTORICAL": self.anchor["HISTORICAL"]},
                        {**self.anchor, "OTHER": self.anchor["CURRENT"]},
                        {"HISTORICAL": self.anchor["CURRENT"], "CURRENT": self.anchor["CURRENT"]}):
            with self.assertRaises(issuer.IssuerHold):
                self.propose(anchors=anchors)
        bad = copy.deepcopy(self.anchor)
        bad["CURRENT"]["extra"] = True
        with self.assertRaises(issuer.IssuerHold):
            self.propose(anchors=bad)
        self.observed["CURRENT"]["extra"] = True
        with self.assertRaises(issuer.IssuerHold):
            self.propose()


    def sealed_inputs(self):
        files, anchors = {}, {}
        for phase in ("HISTORICAL", "CURRENT"):
            observed = self.observed[phase]
            files[phase] = {
                "collected.json": json.dumps(observed["collected_manifest"]).encode(),
                "executed.json": json.dumps(observed["executed_manifest"]).encode(),
                "junit.xml": observed["junit_file"].read_bytes(),
            }
            anchors[phase] = {
                "identity": copy.deepcopy(self.expected), "phase": phase,
                "scope_sha256": dual._scope_digest(self.plan, phase),
                "plan_sha256": dual.canonical_digest(self.plan),
                "collected_manifest": copy.deepcopy(self.anchor[phase]["collected_manifest"]),
                "pytest_exit_code": 0,
                "file_sha256": {name: hashlib.sha256(raw).hexdigest()
                                for name, raw in files[phase].items()},
            }
        return anchors, files

    def propose_sealed(self, anchors, phase_files):
        return issuer.propose_sealed_control_receipt(
            plan=self.plan, expected=self.expected,
            trusted_plan_sha256=dual.canonical_digest(self.plan),
            anchors=anchors, phase_files=phase_files)

    def test_sealed_files_match_existing_wire_receipt_without_path_read(self):
        anchors, files = self.sealed_inputs()
        reference = self.propose()
        for observed in self.observed.values():
            observed["junit_file"].unlink()
        result = self.propose_sealed(anchors, files)
        self.assertEqual(result["status"], "PROPOSED_SEALED_CONTROL_RECEIPT_CONTENT_MATCH_ONLY")
        self.assertEqual(result["receipt"], reference["receipt"])
        self.assertEqual(result["evidence"], reference["evidence"])
        self.assertEqual(result["sealed_input_sha256"], {
            phase: anchors[phase]["file_sha256"] for phase in ("HISTORICAL", "CURRENT")})
        self.assertEqual(result["trusted_provenance"], "NO_VERIFICADO")
        self.assertTrue(all(result[key] is False for key in (
            "release_authority", "artifact_admission", "physical_custody_certified",
            "automatic_go", "runtime_authority", "application_exclusions_activated")))
        self.assertNotIn("synthetic-case", json.dumps(result))
        self.assertNotIn("test_keep", json.dumps(result))

    def test_sealed_bytes_reject_untrusted_paths_changed_bytes_and_extra_members(self):
        for name in ("collected.json", "executed.json", "junit.xml"):
            for mode in ("changed", "mutable", "path", "missing", "unbound"):
                with self.subTest(name=name, mode=mode):
                    anchors, files = self.sealed_inputs()
                    if mode == "changed":
                        files["CURRENT"][name] += b" "
                    elif mode == "mutable":
                        files["CURRENT"][name] = bytearray(files["CURRENT"][name])
                    elif mode == "path":
                        files["CURRENT"][name] = str(self.observed["CURRENT"]["junit_file"])
                    elif mode == "missing":
                        files["CURRENT"].pop(name)
                    else:
                        anchors["CURRENT"]["file_sha256"].pop(name)
                    with self.assertRaises(issuer.IssuerHold):
                        self.propose_sealed(anchors, files)
        anchors, files = self.sealed_inputs()
        files["CURRENT"]["../unexpected"] = b"sensitive payload"
        with self.assertRaises(issuer.IssuerHold):
            self.propose_sealed(anchors, files)

    def test_sealed_byte_bounds_missing_phase_and_anchor_extra_fail_closed(self):
        anchors, files = self.sealed_inputs()
        with mock.patch.dict(issuer.SEALED_FILE_LIMITS, {"collected.json": 1}):
            with self.assertRaisesRegex(issuer.IssuerHold, "CONTROL_ISSUER_SEALED_FILE_UNVERIFIED"):
                self.propose_sealed(anchors, files)
        files["CURRENT"]["junit.xml"] = b""
        anchors["CURRENT"]["file_sha256"]["junit.xml"] = hashlib.sha256(b"").hexdigest()
        with self.assertRaises(issuer.IssuerHold):
            self.propose_sealed(anchors, files)
        anchors, files = self.sealed_inputs()
        anchors["CURRENT"]["file_sha256"]["junit.xml"] = "0" * 64
        with self.assertRaises(issuer.IssuerHold):
            self.propose_sealed(anchors, files)
        anchors, files = self.sealed_inputs()
        with self.assertRaises(issuer.IssuerHold):
            self.propose_sealed(anchors, {"CURRENT": files["CURRENT"]})
        anchors["CURRENT"]["source_secret"] = "not allowed"
        with self.assertRaises(issuer.IssuerHold) as error:
            self.propose_sealed(anchors, files)
        self.assertNotIn("not allowed", str(error.exception))

    def test_sealed_binding_rejects_wrong_attempt_phase_scope_and_exit(self):
        for field, value in (
            ("identity", {**self.expected, "run_attempt": 4}),
            ("phase", "HISTORICAL"), ("scope_sha256", "0" * 64),
            ("plan_sha256", "f" * 64),
            ("pytest_exit_code", True), ("pytest_exit_code", 1),
        ):
            with self.subTest(field=field):
                anchors, files = self.sealed_inputs()
                anchors["CURRENT"][field] = value
                with self.assertRaises(issuer.IssuerHold):
                    self.propose_sealed(anchors, files)
        anchors, files = self.sealed_inputs()
        files["HISTORICAL"], files["CURRENT"] = files["CURRENT"], files["HISTORICAL"]
        with self.assertRaises(issuer.IssuerHold):
            self.propose_sealed(anchors, files)

    def test_resealed_invalid_manifests_junit_and_independent_collection_remain_red(self):
        for name, raw in (
            ("collected.json", b'{"schema_version":1,"schema_version":1}'),
            ("executed.json", b"NaN"), ("junit.xml", b"not xml"),
        ):
            with self.subTest(name=name):
                anchors, files = self.sealed_inputs()
                files["CURRENT"][name] = raw
                anchors["CURRENT"]["file_sha256"][name] = hashlib.sha256(raw).hexdigest()
                with self.assertRaises(issuer.IssuerHold):
                    self.propose_sealed(anchors, files)
        anchors, files = self.sealed_inputs()
        self.bind("CURRENT", CURRENT_NODES + [CURRENT + "::test_forged"])
        _, tampered = self.sealed_inputs()
        files["CURRENT"] = tampered["CURRENT"]
        anchors["CURRENT"]["file_sha256"] = {
            name: hashlib.sha256(raw).hexdigest() for name, raw in files["CURRENT"].items()}
        with self.assertRaises(issuer.IssuerHold):
            self.propose_sealed(anchors, files)
        self.bind("CURRENT", CURRENT_NODES, aggregate_errors="1")
        anchors, files = self.sealed_inputs()
        with self.assertRaises(issuer.IssuerHold):
            self.propose_sealed(anchors, files)


if __name__ == "__main__":
    unittest.main()
