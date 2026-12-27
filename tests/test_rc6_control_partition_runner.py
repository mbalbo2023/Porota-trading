"""Mini subprocess canary; never executes the real historical/product suite."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_partition_runner as runner
from scripts import rc6_dual_suite_plan as dual

FIRST = "tests/test_first.py"
SECOND = "tests/test_second.py"
HISTORY = "tests/test_history.py"
MOVED = FIRST + "::TestPhase::test_moved"
NODES = [FIRST + "::TestPhase::test_pass", SECOND + "::test_values[uno]",
         SECOND + "::test_values[dos]"]


class RunnerCanary(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        self.source = self.base / "source"
        self.source.mkdir()
        self.evidence = self.base / "private"
        self.evidence.mkdir(mode=0o700)
        self.plan = {
            "schema": "rc6.dual-suite-plan.v4", "state": "SOURCE_BRIDGE_HOLD_PROPOSAL",
            "historical_commit": dual.HISTORY, "historical_tree": dual.HISTORY_TREE,
            "release_receipt_trust": "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER",
            "application_partition_activated": False, "automatic_go": False,
            "future_control": {
                "current_modules": [FIRST, SECOND], "historical_modules": [HISTORY],
                "historical_exact_nodes": [MOVED],
                "historical_whole_module_nodes": [HISTORY + "::test_whole"],
            },
        }
        self.write(dual.POLICY, json.dumps(self.plan))
        self.write(".github/control-ci-pytest.ini", "[pytest]\n")
        self.write(FIRST, """import unittest
class TestPhase(unittest.TestCase):
    def test_moved(self):
        raise AssertionError("historical node must not execute")
    def test_pass(self):
        for v in (1, 2):
            with self.subTest(v=v):
                self.assertGreater(v, 0)
""")
        self.write(SECOND, 'import os, pytest\n@pytest.mark.parametrize("value", ["uno","dos"])\ndef test_values(value):\n    assert value and "RC6_SYNTHETIC_SECRET" not in os.environ\n')
        for name in ("rc6_ci_pytest_identity.py", "rc6_ci_shard_quorum.py"):
            self.write("scripts/" + name, "raise AssertionError('untrusted plugin loaded')\n")
        self.git("init", "-q")
        self.git("config", "user.email", "synthetic@example.invalid")
        self.git("config", "user.name", "Synthetic canary")
        self.commit()
        self.pins = {n: hashlib.sha256((Path(runner.__file__).resolve().parent / n).read_bytes()).hexdigest()
                     for n in runner.TRUSTED_PLUGIN_FILES}

    def write(self, name, content):
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.source), *args], text=True).strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "synthetic canary")
        self.expected = {
            "repository": dual.REPO, "workflow_path": dual.CONTROL_WORKFLOW,
            "candidate_sha": self.git("rev-parse", "HEAD"),
            "candidate_tree_sha": self.git("rev-parse", "HEAD^{tree}"),
            "run_id": 7, "run_attempt": 1,
        }

    def run_phase(self, **kwargs):
        return runner.run_control_partition(**{
            "phase": "CURRENT", "plan": self.plan,
            "trusted_plan_sha256": dual.canonical_digest(self.plan),
            "expected": self.expected, "source_root": self.source,
            "evidence_parent": self.evidence,
            "trusted_collection": shards.manifest(self.expected["candidate_sha"],
                                                  self.expected["candidate_tree_sha"], NODES),
            "trusted_plugin_pins": self.pins, **kwargs})

    def test_real_current_canary_exact_nodes_private_digest_no_authority(self):
        with patch.dict(os.environ, {"RC6_SYNTHETIC_SECRET": "not-real"}):
            receipt = self.run_phase()
        self.assertEqual(receipt["status"], "LOCAL_PARTITION_EVIDENCE_MATCH_ONLY")
        self.assertEqual((receipt["collected"], receipt["executed"]), (3, 3))
        self.assertEqual(receipt["scope_sha256"], dual._scope_digest(self.plan, "CURRENT"))
        self.assertEqual(receipt["trusted_provenance"], "NO_VERIFICADO")
        for flag in ("runtime_authority", "artifact_admission", "release_authority",
                     "physical_custody_certified", "automatic_go", "network_isolation_certified"):
            self.assertIs(receipt[flag], False)
        evidence = Path(receipt["local_evidence_dir"])
        self.assertEqual(evidence.parent, self.evidence)
        self.assertEqual(stat.S_IMODE(evidence.stat().st_mode), 0o500)
        self.assertEqual(set(p.name for p in evidence.iterdir()),
                         {"collected.json", "executed.json", "junit.xml"})
        for name, digest in receipt["file_sha256"].items():
            p = evidence / name
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), digest)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o400)
        m = json.loads((evidence / "collected.json").read_bytes())
        self.assertEqual(m["nodeids"], sorted(NODES))
        self.assertEqual(m, json.loads((evidence / "executed.json").read_bytes()))
        self.assertNotIn("test_values", json.dumps(receipt))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_selection_and_wrong_pins(self):
        h = runner.phase_selection(plan=self.plan, expected=self.expected,
                                   trusted_plan_sha256=dual.canonical_digest(self.plan),
                                   phase="HISTORICAL")
        self.assertEqual(h["selectors"], [HISTORY, MOVED])
        self.assertEqual(h["excluded_exact_nodes"], [])
        self.assertEqual(h["source_sha"], dual.HISTORY)
        for kwargs in (
                {"phase": "HISTORICAL"}, {"phase": "BOTH"},
                {"trusted_plan_sha256": "f" * 64},
                {"expected": {**self.expected, "candidate_tree_sha": "f" * 40}},
                {"trusted_plugin_pins": {**self.pins, "rc6_ci_pytest_identity.py": "f" * 64}},
                {"evidence_parent": self.source}):
            with self.subTest(kwargs=list(kwargs)), self.assertRaises(runner.RunnerHold):
                self.run_phase(**kwargs)
        self.evidence.chmod(0o755)
        with self.assertRaises(runner.RunnerHold):
            self.run_phase()
        self.evidence.chmod(0o700)
        self.write("untracked.txt", "not-source")
        with self.assertRaises(runner.RunnerHold):
            self.run_phase()
        self.assertEqual(list(self.evidence.iterdir()), [])

    def test_independent_collection_omitted_extra_and_moved_nodes_stop(self):
        for nodes in (NODES[:-1], NODES + [SECOND + "::test_fake"], NODES + [MOVED]):
            anchor = shards.manifest(self.expected["candidate_sha"],
                                     self.expected["candidate_tree_sha"], nodes)
            with self.subTest(nodes=nodes), self.assertRaises(runner.RunnerHold):
                self.run_phase(trusted_collection=anchor)
            self.assertEqual(list(self.evidence.iterdir()), [])

    def test_skip_failure_or_absent_moved_node_stop(self):
        for body in ("pytest.skip('synthetic')", "assert False",
                     'from pathlib import Path; Path("untracked.txt").write_text(value)'):
            self.write(SECOND, 'import pytest\n@pytest.mark.parametrize("value", ["uno","dos"])\ndef test_values(value): ' + body + '\n')
            self.commit()
            with self.subTest(body=body), self.assertRaises(runner.RunnerHold):
                self.run_phase()
            self.assertEqual(list(self.evidence.iterdir()), [])
            if (self.source / "untracked.txt").exists():
                (self.source / "untracked.txt").unlink()
        self.write(FIRST, "import unittest\nclass TestPhase(unittest.TestCase):\n    def test_pass(self): self.assertTrue(True)\n")
        self.commit()
        with self.assertRaises(runner.RunnerHold):
            self.run_phase()
        self.assertEqual(list(self.evidence.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
