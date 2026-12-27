"""Permanent offline guard for exact active/archival JUnit union."""
from pathlib import Path
import json
import tempfile
import unittest
from xml.etree import ElementTree as ET

from scripts import rc6_ci_sdk_partition as sdk
from scripts import rc6_ci_shard_quorum as shards
from scripts.rc6_ci_junit_quorum import JunitQuorumRed, verify_parallel
from scripts.rc6_ci_pytest_identity import nodeid_digest, PROPERTY


class SDKPartitionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / "tests").mkdir()
        (self.root / "ops/policy").mkdir(parents=True)
        (self.root / "tests/test_plain.py").write_text("")
        (self.root / "tests/test_mixed.py").write_text("")
        (self.root / "tests/test_archived.py").write_text("")
        self.active = "tests/test_plain.py::test_active"
        self.shared = "tests/test_mixed.py::test_native"
        self.legacy = "tests/test_mixed.py::test_legacy[42]"
        self.archived = "tests/test_archived.py::test_archived"
        self.ids = [self.active, self.shared, self.legacy, self.archived]
        self.policy = {
            "schema": 1,
            "modules": {"tests/test_archived.py": "Archive-only transport"},
            "nodeids": {"tests/test_mixed.py::test_legacy": "Retired SDK invocation"},
        }

    def write_policy(self):
        (self.root / sdk.POLICY).write_text(json.dumps(self.policy))

    def test_exact_mixed_scope_and_full_selected_union(self):
        self.write_policy()
        active, archived, digest = sdk.policy_partition(self.root, self.ids, self.ids)
        self.assertEqual(active, {self.active, self.shared})
        self.assertEqual(archived, {self.legacy, self.archived})
        self.assertEqual(active | archived, set(self.ids))
        self.assertEqual(len(digest), 64)
        # A retired nodeid can be absent from execution, never unexplained.
        active, archived, _ = sdk.policy_partition(self.root, self.ids, self.ids[:-1])
        self.assertEqual(archived, {self.legacy})

    def test_unknown_overlap_and_untracked_rules_rejected(self):
        for policy in (
                {"schema": 1, "modules": {"tests/*": "wildcard"}, "nodeids": {}},
                {"schema": 1, "modules": self.policy["modules"],
                 "nodeids": {"tests/test_archived.py::test_archived": "overlap"}},
                {"schema": 1, "modules": {"tests/test_unknown.py": "not collected"}, "nodeids": {}},
                {"schema": 1, "modules": {}, "nodeids": {}},
        ):
            with self.subTest(policy=policy):
                self.policy = policy
                self.write_policy()
                with self.assertRaises(sdk.SDKPartitionError):
                    sdk.policy_partition(self.root, self.ids, self.ids)

    def write_piece(self, name, ids, failure=False):
        path = self.root / (name + ".xml")
        suite = ET.Element("testsuite", tests=str(len(ids)), errors="0",
                           failures=str(int(failure)), skipped="0")
        for node in ids:
            case = ET.SubElement(suite, "testcase")
            props = ET.SubElement(case, "properties")
            ET.SubElement(props, "property", name=PROPERTY, value=nodeid_digest(node))
            if failure:
                ET.SubElement(case, "failure")
        ET.ElementTree(suite).write(path, encoding="utf-8")
        return {"shard_index": 0,
                "manifest": shards.manifest("a"*40, "b"*40, ids),
                "junit_file": path, "pytest_exit_code": 0}

    def test_verified_children_preserve_original_quorum_and_reject_lost_case(self):
        manifest = shards.manifest("a"*40, "b"*40, self.ids)
        active = self.write_piece("active", [self.active, self.shared])
        archive = self.write_piece("archive", [self.legacy, self.archived])
        combined = self.root / "combined.xml"
        result = sdk.combine_verified_shard(manifest, manifest["nodeids"], [active, archive], combined)
        proof = verify_parallel(manifest, [{"shard_index": 0, "manifest": result,
                                           "junit_file": combined, "pytest_exit_code": 0}], 1,
                              self.root / "all.xml")
        self.assertEqual(proof["executed"], 4)
        self.assertEqual(proof["collection_sha256"], manifest["collection_sha256"])
        for invalid in ([active], [active, archive, archive],
                        [active, self.write_piece("failed-archive", [self.archived, self.legacy], True)]):
            with self.assertRaises((sdk.SDKPartitionError, JunitQuorumRed)):
                sdk.combine_verified_shard(manifest, manifest["nodeids"], invalid, self.root / "bad.xml")


if __name__ == "__main__":
    unittest.main()
