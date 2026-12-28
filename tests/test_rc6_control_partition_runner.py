"""Mini subprocess canary; never executes the real historical/product suite."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_control_partition_runner as runner
from scripts import rc6_control_partition_namespace as namespace
from scripts import rc6_dual_suite_plan as dual

FIRST = "tests/test_first.py"
SECOND = "tests/test_second.py"
HISTORY = "tests/test_history.py"
MOVED = FIRST + "::TestPhase::test_moved"
NODES = [FIRST + "::TestPhase::test_pass", SECOND + "::test_values[uno]",
         SECOND + "::test_values[dos]"]
# Inert test-only values for guards and mocked subprocesses. Never qualify tools.
INERT_NAMESPACE_PINS = {"unshare": "a" * 64, "bwrap": "b" * 64, "setpriv": "c" * 64}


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


    def namespace_pins(self):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in namespace.TOOLS}

    def namespace_probe(self, pins, **options):
        out = self.base / "namespace-out"
        out.mkdir(mode=0o700, exist_ok=True)
        python_code = options.pop("python_code", "pass")
        args = options.pop("args", [])
        diagnostic_probe = options.pop("diagnostic_probe", python_code == "pass" and not args)
        return namespace.run(
            pins=pins, root=self.source, plugin_files=[], writable=[out],
            env={"PATH": "/usr/bin:/bin", "HOME": str(out)}, timeout=options.pop("timeout", 10),
            python_code=python_code, args=args, diagnostic_probe=diagnostic_probe, **options)

    def test_namespace_probe_fixed_diagnostic_codes_never_export_stderr(self):
        import sys
        samples = (
            ("unshare: unshare failed: Operation not permitted", 1, "UNSHARE_PERMISSION"),
            ("bwrap: No permissions to create a new namespace", 1, "BWRAP_NAMESPACE_PERMISSION"),
            ("bwrap: Can't mkdir /synthetic-private: Read-only file system", 1, "BWRAP_SETUP"),
            ("setpriv: failed to execute /synthetic-private", 1, "SETPRIV_SETUP"),
            ("unknown diagnostic synthetic-private", 1, "UNKNOWN"),
            ("", 82, "PYTHON_CHECK_PID"),
            ("", 83, "PYTHON_CHECK_IDENTITY"),
            ("", 84, "PYTHON_CHECK_NAMESPACE"),
            ("", 85, "PYTHON_CHECK_CAPABILITIES"),
            ("", 86, "PYTHON_CHECK_NO_NEW_PRIVS"),
            ("unshare: unshare failed: Operation not permitted\n" + "x" * 20000, 1, "STDERR_BOUND_EXCEEDED"),
        )
        for stderr, status, category in samples:
            with self.subTest(category=category):
                argv = [sys.executable, "-I", "-c",
                        f"import sys; sys.stderr.write({stderr!r}); sys.exit({status})"]
                with patch.object(namespace, "command", return_value=argv):
                    with self.assertRaisesRegex(namespace.NamespaceHold,
                                                "CONTROL_NAMESPACE_SETUP_OR_EXECUTION_RED") as err:
                        self.namespace_probe(INERT_NAMESPACE_PINS, diagnostic_probe=True)
                self.assertEqual(namespace.probe_failure_label(err.exception),
                                 f"PROBE_{category}_EXIT_{status}")
                self.assertNotIn("synthetic-private", str(err.exception))
                self.assertNotIn("synthetic-private", repr(err.exception.__dict__))

    def test_namespace_probe_stderr_saturation_keeps_wall_deadline(self):
        import sys
        argv = [sys.executable, "-I", "-c",
                "import os, time; os.write(2, b'x'*20000); time.sleep(10)"]
        start = time.monotonic()
        with patch.object(namespace, "command", return_value=argv):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.namespace_probe(INERT_NAMESPACE_PINS, diagnostic_probe=True, timeout=0.3)
        self.assertLess(time.monotonic() - start, 3)

    def test_namespace_probe_rejects_arbitrary_code_and_never_classifies_it(self):
        import sys
        with patch.object(namespace, "command") as command:
            with self.assertRaisesRegex(namespace.NamespaceHold, "CONTROL_NAMESPACE_DIAGNOSTIC_NOT_INERT"):
                self.namespace_probe(INERT_NAMESPACE_PINS, diagnostic_probe=True, python_code="raise SystemExit(1)")
            command.assert_not_called()
        argv = [sys.executable, "-I", "-c",
                "import sys; sys.stderr.write('unshare: unshare failed: Operation not permitted'); sys.exit(1)"]
        with patch.object(namespace, "command", return_value=argv):
            with self.assertRaisesRegex(namespace.NamespaceHold, "^CONTROL_NAMESPACE_SETUP_OR_EXECUTION_RED$") as err:
                self.namespace_probe(INERT_NAMESPACE_PINS, diagnostic_probe=False, python_code="raise SystemExit(1)")
        self.assertEqual(namespace.probe_failure_label(err.exception), "PROBE_UNCLASSIFIED")

    def test_strict_tool_pin_missing_wrong_and_overlap_hold_no_fallback(self):
        for pins in ({}, {"unshare": "a" * 64}, {"unshare": "a" * 64,
                      "bwrap": "b" * 64, "setpriv": "c" * 64}):
            with self.subTest(pins=list(pins)), self.assertRaises(runner.RunnerHold):
                self.run_phase(namespace_tool_pins=pins)
            self.assertEqual(list(self.evidence.iterdir()), [])
        # The existing uncontained path remains a separate local-only proof,
        # not a fallback if explicitly requested tools fail.
        self.assertFalse(self.run_phase()["namespace_drain_observed"])

    def test_actual_strict_kernel_canary_or_explicit_hold(self):
        try:
            pins = self.namespace_pins()
            self.namespace_probe(pins)
        except (OSError, namespace.NamespaceHold, subprocess.SubprocessError) as error:
            if os.environ.get("RC6_REQUIRE_NAMESPACE_CANARY") == "1":
                self.fail("actual Linux namespace canary required but setup failed: "
                          + namespace.probe_failure_label(error))
            # Source CI on hosts without this facility establishes only red
            # behavior; never skip and never treat that as hosted isolation.
            with self.assertRaises(runner.RunnerHold):
                self.run_phase(namespace_tool_pins=locals().get("pins", {}))
            self.assertEqual(list(self.evidence.iterdir()), [])
            return
        secret = self.base / "outside-collector-private"
        secret.write_text("synthetic-private-only")
        out = self.base / "namespace-out"
        program = r"""
from pathlib import Path
import os, subprocess, sys, time
outside, readonly, out = map(Path, sys.argv[1:])
assert not outside.exists()
assert not Path('/run').exists()
try:
    (readonly / 'forbidden').write_text('not allowed')
except OSError:
    pass
else:
    raise AssertionError('source not readonly')
assert subprocess.run(['/usr/bin/unshare','--user','/bin/true'],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0
assert all(line.strip().split(':')[0] == 'lo' for line in Path('/proc/net/dev').read_text().splitlines()[2:])
assert len(Path('/proc/net/route').read_text().splitlines()) <= 1
readfd, writefd = os.pipe()
pid = os.fork()
if pid == 0:
    os.close(readfd)
    os.setsid()
    if os.fork() != 0:
        os._exit(0)
    (out / 'daemon-started').write_text('yes')
    os.write(writefd, b'1'); os.close(writefd)
    time.sleep(1.5)
    (out / 'descendant-escaped').write_text('bad')
    os._exit(0)
os.close(writefd)
assert os.read(readfd, 1) == b'1'
os.close(readfd)
"""
        self.namespace_probe(pins, python_code=program,
                             args=[str(secret), str(self.source), str(out)])
        self.assertTrue((out / "daemon-started").is_file())
        time.sleep(1.8)
        self.assertFalse((out / "descendant-escaped").exists())
        self.assertFalse((self.source / "forbidden").exists())
        self.assertEqual(secret.read_text(), "synthetic-private-only")
        receipt = self.run_phase(namespace_tool_pins=pins)
        self.assertTrue(receipt["namespace_drain_observed"])
        self.assertTrue(receipt["isolated_output_sealed"])
        self.assertFalse(receipt["physical_custody_certified"])
        self.assertFalse(receipt["release_authority"])
        self.assertFalse(receipt["network_isolation_certified"])
        self.assertEqual((receipt["collected"], receipt["executed"]), (3, 3))
        for name, digest in receipt["file_sha256"].items():
            evidence_file = Path(receipt["local_evidence_dir"]) / name
            self.assertEqual(hashlib.sha256(evidence_file.read_bytes()).hexdigest(), digest)
            self.assertEqual(stat.S_IMODE(evidence_file.stat().st_mode), 0o400)


    def test_strict_checkout_rejects_persisted_transport_configuration(self):
        self.git("config", "http.https://github.com/.extraheader", "synthetic-not-secret")
        with self.assertRaisesRegex(runner.RunnerHold, "CONTROL_NAMESPACE_CHECKOUT_CONFIG_UNVERIFIED") as error:
            self.run_phase(namespace_tool_pins={})
        self.assertNotIn("synthetic-not-secret", str(error.exception))
        self.assertEqual(list(self.evidence.iterdir()), [])

    def test_actual_namespace_timeout_has_no_late_descendant(self):
        try:
            pins = self.namespace_pins()
            self.namespace_probe(pins)
        except (OSError, namespace.NamespaceHold, subprocess.SubprocessError) as error:
            if os.environ.get("RC6_REQUIRE_NAMESPACE_CANARY") == "1":
                self.fail("actual Linux namespace canary required but setup failed: "
                          + namespace.probe_failure_label(error))
            with self.assertRaises(runner.RunnerHold):
                self.run_phase(namespace_tool_pins=locals().get("pins", {}))
            return
        out = self.base / "namespace-out"
        code = r"""
import os, sys, time
from pathlib import Path
out = Path(sys.argv[1])
if os.fork() == 0:
    os.setsid()
    (out / 'timeout-daemon-started').write_text('yes')
    time.sleep(2.5)
    (out / 'timeout-daemon-escaped').write_text('bad')
    os._exit(0)
time.sleep(10)
"""
        with self.assertRaises(subprocess.TimeoutExpired):
            self.namespace_probe(pins, python_code=code, args=[str(out)], timeout=1.0)
        self.assertTrue((out / "timeout-daemon-started").is_file())
        time.sleep(2.7)
        self.assertFalse((out / "timeout-daemon-escaped").exists())

    def collect_phase(self, **kwargs):
        return runner.collect_control_partition(**{
            "phase": "CURRENT", "plan": self.plan,
            "trusted_plan_sha256": dual.canonical_digest(self.plan),
            "expected": self.expected, "collector_job_id": 987,
            "source_root": self.source, "evidence_parent": self.evidence,
            "trusted_plugin_pins": self.pins, "namespace_tool_pins": dict(INERT_NAMESPACE_PINS),
            **kwargs})

    def test_collector_only_seals_actual_collection_without_trust(self):
        try:
            pins = self.namespace_pins()
            self.namespace_probe(pins)
        except (OSError, namespace.NamespaceHold, subprocess.SubprocessError) as error:
            if os.environ.get("RC6_REQUIRE_NAMESPACE_CANARY") == "1":
                self.fail("actual Linux namespace canary required but setup failed: "
                          + namespace.probe_failure_label(error))
            with patch.object(runner, "_run_pytest") as execute, self.assertRaises(runner.RunnerHold):
                self.collect_phase(namespace_tool_pins={})
            execute.assert_not_called()
            self.assertEqual(list(self.evidence.iterdir()), [])
            return
        proof = self.collect_phase(namespace_tool_pins=pins)
        self.assertEqual(proof["status"], "LOCAL_CONTROL_COLLECTION_SEAL_ONLY")
        self.assertEqual(proof["identity"], self.expected)
        self.assertEqual(proof["collector_job_id"], 987)
        self.assertEqual(proof["phase"], "CURRENT")
        self.assertEqual(proof["collected"], 3)
        self.assertEqual(proof["trusted_provenance"], "NO_VERIFICADO")
        self.assertTrue(proof["namespace_drain_observed"])
        for flag in ("independent_collection_certified", "physical_custody_certified",
                     "artifact_admission", "release_authority", "runtime_authority", "automatic_go"):
            self.assertIs(proof[flag], False)
        self.assertNotIn("test_values", json.dumps(proof))
        evidence = Path(proof["local_evidence_dir"])
        path = evidence / "collected.json"
        self.assertEqual({p.name for p in evidence.iterdir()}, {"collected.json"})
        self.assertEqual(stat.S_IMODE(evidence.stat().st_mode), 0o500)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
        self.assertEqual(proof["file_sha256"], {"collected.json": hashlib.sha256(path.read_bytes()).hexdigest()})
        self.assertEqual(json.loads(path.read_bytes()), shards.manifest(
            self.expected["candidate_sha"], self.expected["candidate_tree_sha"], NODES))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_collector_seals_historical_scope_not_candidate_identity(self):
        try:
            pins = self.namespace_pins()
            self.namespace_probe(pins)
        except (OSError, namespace.NamespaceHold, subprocess.SubprocessError) as error:
            if os.environ.get("RC6_REQUIRE_NAMESPACE_CANARY") == "1":
                self.fail("actual Linux namespace canary required but setup failed: "
                          + namespace.probe_failure_label(error))
            with patch.object(runner, "_run_pytest") as execute, self.assertRaises(runner.RunnerHold):
                self.collect_phase(phase="HISTORICAL", namespace_tool_pins={})
            execute.assert_not_called()
            self.assertEqual(list(self.evidence.iterdir()), [])
            return
        candidate = self.expected.copy()
        # Both historical tests would fail if run rather than collected.
        self.write(HISTORY, "def test_whole(): raise AssertionError('collection only')\n")
        self.commit()
        historical_sha = self.expected["candidate_sha"]
        historical_tree = self.expected["candidate_tree_sha"]
        self.expected = candidate
        self.plan.update(historical_commit=historical_sha, historical_tree=historical_tree)
        with patch.object(dual, "HISTORY", historical_sha), patch.object(dual, "HISTORY_TREE", historical_tree):
            proof = self.collect_phase(phase="HISTORICAL", namespace_tool_pins=pins)
            self.assertEqual(proof["scope_sha256"], dual._scope_digest(self.plan, "HISTORICAL"))
        self.assertEqual(proof["identity"], candidate)
        self.assertEqual(proof["source_sha"], historical_sha)
        self.assertEqual(proof["source_tree_sha"], historical_tree)
        self.assertNotEqual(proof["source_sha"], proof["identity"]["candidate_sha"])
        path = Path(proof["local_evidence_dir"]) / "collected.json"
        self.assertEqual(json.loads(path.read_bytes()), shards.manifest(
            historical_sha, historical_tree, [HISTORY + "::test_whole", MOVED]))
        self.assertIs(proof["independent_collection_certified"], False)

    def test_collection_requires_explicit_job_identity_and_namespace_never_falls_back(self):
        for options, reason in (
                ({"collector_job_id": 0}, "CONTROL_COLLECTION_JOB_ID_REQUIRED"),
                ({"collector_job_id": True}, "CONTROL_COLLECTION_JOB_ID_REQUIRED"),
                ({"expected": {**self.expected, "candidate_tree_sha": "f" * 40}}, "CONTROL_RUNNER_SOURCE_UNVERIFIED"),
                ({"namespace_tool_pins": None}, "CONTROL_COLLECTION_NAMESPACE_REQUIRED"),
                ({"namespace_tool_pins": {}}, "CONTROL_COLLECTION_EVIDENCE_UNVERIFIED"),
                ({"trusted_plan_sha256": "f" * 64}, "CONTROL_RUNNER_PLAN_UNVERIFIED")):
            with self.subTest(options=options), patch.object(self, "namespace_pins", side_effect=AssertionError(
                    "guard fixture must not read namespace executables")) as read_pins, patch.object(
                    runner, "_run_pytest") as execute, self.assertRaisesRegex(runner.RunnerHold, reason):
                self.collect_phase(**options)
            read_pins.assert_not_called()
            execute.assert_not_called()
            self.assertEqual(list(self.evidence.iterdir()), [])

    def test_collector_actual_missing_tool_is_fail_closed_without_execution(self):
        absent = self.base / "missing-bin" / "bwrap"
        self.assertFalse(absent.exists())
        # Real tool verifier, absent file first so the failure does not depend
        # on which other tools happen to be installed in product/source CI.
        tools = (absent, *(p for p in namespace.TOOLS if p.name != "bwrap"))
        original_lstat = Path.lstat
        observed = []
        def observe_missing(path, *args, **kwargs):
            if path == absent:
                observed.append(path)
            return original_lstat(path, *args, **kwargs)
        with patch.object(namespace, "TOOLS", tools), patch.object(Path, "lstat", observe_missing), patch.object(
                runner, "_run_pytest") as execute, self.assertRaisesRegex(
                runner.RunnerHold, "CONTROL_COLLECTION_EVIDENCE_UNVERIFIED"):
            self.collect_phase()
        self.assertEqual(observed, [absent])
        execute.assert_not_called()
        self.assertEqual(list(self.evidence.iterdir()), [])

    def test_missing_forged_or_red_collection_never_seals(self):
        valid = shards.manifest(self.expected["candidate_sha"], self.expected["candidate_tree_sha"], NODES)
        forged_source = shards.manifest("f" * 40, self.expected["candidate_tree_sha"], NODES)
        forged_scope = shards.manifest(self.expected["candidate_sha"], self.expected["candidate_tree_sha"], [*NODES, MOVED])
        foreign = shards.manifest(self.expected["candidate_sha"], self.expected["candidate_tree_sha"], [*NODES, "tests/test_foreign.py::test_foreign"])
        missing_module = shards.manifest(self.expected["candidate_sha"], self.expected["candidate_tree_sha"], NODES[1:])
        for label, document, exit_code, extra in (
                ("missing", None, 0, False), ("source", forged_source, 0, False),
                ("scope", forged_scope, 0, False), ("foreign", foreign, 0, False),
                ("missing-module", missing_module, 0, False),
                ("valid-but-red", valid, 1, False), ("extra", valid, 0, True)):
            def fake(root, selected, plugin_root, pins, evidence, work, *, collect, namespace_tool_pins):
                self.assertTrue(collect)
                self.assertIsNotNone(namespace_tool_pins)
                if document is not None:
                    p = evidence / "collected.json"
                    p.write_text(json.dumps(document))
                    p.chmod(0o600)
                if extra:
                    (evidence / "extra").touch(mode=0o600)
                return exit_code
            # The negative case is the manifest/exit boundary, not tool
            # installation. Mock only the tool verification and child; assert
            # both were reached rather than accepting an earlier tool HOLD.
            with self.subTest(label=label), patch.object(namespace, "verify_tools") as verify, patch.object(
                    runner, "_run_pytest", side_effect=fake) as execute, self.assertRaises(runner.RunnerHold):
                self.collect_phase()
            verify.assert_called_once_with(INERT_NAMESPACE_PINS)
            execute.assert_called_once()
            self.assertEqual(list(self.evidence.iterdir()), [])

    def test_existing_execution_rejects_collection_nonzero_even_with_matching_manifest(self):
        def fake(root, selected, plugin_root, pins, evidence, work, *, collect, namespace_tool_pins):
            self.assertTrue(collect, "execution must not start after collector RED")
            path = evidence / "collected.json"
            path.write_text(json.dumps(shards.manifest(self.expected["candidate_sha"], self.expected["candidate_tree_sha"], NODES)))
            path.chmod(0o600)
            return 1
        with patch.object(runner, "_run_pytest", side_effect=fake) as execute, self.assertRaisesRegex(
                runner.RunnerHold, "CONTROL_RUNNER_COLLECTION_RED_OR_INCOMPLETE"):
            self.run_phase(namespace_tool_pins=dict(INERT_NAMESPACE_PINS))
        execute.assert_called_once()
        self.assertEqual(list(self.evidence.iterdir()), [])


    def _cp311_profile_fixture(self):
        from scripts import rc6_control_cp311_launch as launch
        root=self.base/"private-cp311"
        root.mkdir(mode=0o700)
        (root/"python/bin").mkdir(parents=True)
        executable=root/"python/bin/python3.11"
        executable.write_bytes(b"synthetic, never execute")
        executable.chmod(0o700)
        (root/"python/lib/python3.11/lib-dynload").mkdir(parents=True)
        (root/"python/lib/libpython3.11.so.1.0").write_bytes(b"synthetic libpython, never execute")
        (root/"site").mkdir()
        return launch.CP311LaunchProfile(root,"d"*64)

    def test_cp311_namespace_profile_readonly_mount_no_ambient_prefix_and_drain(self):
        profile=self._cp311_profile_fixture()
        ambient=self.base/"ambient"
        ambient.mkdir()
        options={"pins":dict(INERT_NAMESPACE_PINS),"root":self.source,"plugin_files":[],
                 "writable":[self.evidence],"python_code":runner._BOOTSTRAP,
                 "args":["plugin","{}","CURRENT","[]","[]"],"env":{},"launch_profile":profile}
        with patch.object(namespace,"verify_tools"),patch.object(namespace.sys,"prefix",str(ambient)), \
                patch.object(namespace.sys,"base_prefix",str(ambient)),patch.object(namespace.sys,"executable",str(ambient/"python")):
            argv=namespace.command(**options)
            ro=[argv[i+1:i+3] for i,flag in enumerate(argv) if flag=="--ro-bind"]
            self.assertEqual(ro.count([str(profile.readonly_root)]*2),1)
            self.assertEqual(ro.count([str(profile.readonly_root/"python"),"/opt/hostedtoolcache/Python/3.11.18/x64"]),1)
            self.assertNotIn([str(ambient)]*2,ro)
            self.assertFalse(any(source.startswith("/opt/hostedtoolcache") for source,_ in ro))
            for env in ({"LD_LIBRARY_PATH":"/tmp/ambient"},{"LD_PRELOAD":"/tmp/ambient.so"}):
                with self.assertRaisesRegex(namespace.NamespaceHold,"CONTROL_NAMESPACE_CP311_AMBIENT_ENV"):
                    namespace.command(**{**options,"env":env})
            # Alias is a reserved target as well as the host source. No
            # physical creation/access to the compiled path on the host.
            original_resolve=Path.resolve
            with patch.object(Path,"resolve",lambda path,*a,**k:
                              path if path==profile.python_prefix else original_resolve(path,*a,**k)):
                with self.assertRaisesRegex(namespace.NamespaceHold,"CONTROL_NAMESPACE_MOUNT_OVERLAP"):
                    namespace.command(**{**options,"writable":[profile.python_prefix]})

            offset=argv.index("--no-new-privs")+1
            self.assertEqual(argv[offset:offset+5],[str(profile.executable),"-I","-S","-B","-c"])
            self.assertEqual(argv[offset+5],profile.startup_guard+namespace.CHECK+profile.overlay_guard+runner._BOOTSTRAP)
            with self.assertRaisesRegex(namespace.NamespaceHold,"CONTROL_NAMESPACE_MOUNT_OVERLAP"):
                namespace.command(**{**options,"writable":[profile.site_overlay]})
            unexpected=profile.readonly_root/"unexpected"
            unexpected.write_text("not part of runtime profile")
            with self.assertRaisesRegex(namespace.NamespaceHold,"CONTROL_NAMESPACE_CP311_ROOT_UNVERIFIED"):
                namespace.command(**options)
            unexpected.unlink()
            with patch.object(namespace.subprocess,"Popen") as popen:
                popen.return_value.wait.return_value=0
                observed=namespace.run(timeout=1,**options)
                self.assertIs(type(observed),namespace.ProfileDrain)
                self.assertEqual(observed.contract_sha256,profile.contract_sha256)
                self.assertEqual(observed.runtime_binding_sha256,profile.runtime_binding_sha256)
                popen.return_value.wait.return_value=82
                with self.assertRaises(namespace.NamespaceHold):
                    namespace.run(timeout=1,**options)
            with self.assertRaises(namespace.NamespaceHold):
                namespace.run(timeout=1,diagnostic_probe=True,**{**options,"python_code":"pass","args":[]})

    def _fake_cp311_namespace(self, profile, calls, defect=None):
        from xml.etree import ElementTree as ET
        from scripts import rc6_ci_pytest_identity as identity
        def fake(**kw):
            self.assertEqual(kw["launch_profile"],profile)
            self.assertEqual(kw["pins"],INERT_NAMESPACE_PINS)
            path=Path(kw["env"]["RC6_CI_MANIFEST_PATH"])
            calls.append(path.name)
            manifest=shards.manifest(self.expected["candidate_sha"],self.expected["candidate_tree_sha"],NODES)
            path.write_text(json.dumps(manifest));path.chmod(0o600)
            if path.name=="executed.json":
                root=ET.Element("testsuites")
                suite=ET.SubElement(root,"testsuite",tests=str(len(NODES)),failures="0",errors="0",skipped="0")
                for node in NODES:
                    case=ET.SubElement(suite,"testcase",name="synthetic")
                    props=ET.SubElement(case,"properties")
                    ET.SubElement(props,"property",name=identity.PROPERTY,value=identity.nodeid_digest(node))
                target=path.parent/"junit.xml"
                target.write_bytes(ET.tostring(root,encoding="utf-8"));target.chmod(0o600)
            if defect=="plain-zero" or defect=="second-plain-zero" and path.name=="executed.json":
                return 0
            return namespace.ProfileDrain(0,"f"*64 if defect=="wrong-contract" else profile.contract_sha256,
                                          profile.runtime_binding_sha256)
        return fake

    def test_cp311_phase_hook_binds_every_drained_and_sealed_launch(self):
        from scripts import rc6_control_cp311_launch as launch
        profile=self._cp311_profile_fixture()
        calls=[]
        adapter=launch.make_runtime_adapter(runner.launch_control_phase)
        common={"runtime_root":profile.runtime_root,"runtime_binding_sha256":profile.runtime_binding_sha256,
                "phase":"CURRENT","plan":self.plan,"trusted_plan_sha256":dual.canonical_digest(self.plan),
                "expected":self.expected,"source_root":self.source,"evidence_parent":self.evidence,
                "trusted_plugin_pins":self.pins,"namespace_tool_pins":dict(INERT_NAMESPACE_PINS)}
        with patch.object(namespace,"verify_tools"),patch.object(namespace,"run",side_effect=self._fake_cp311_namespace(profile,calls)):
            collector=adapter(role="COLLECT",role_job_id=101,collector_job_id=101,**common)
            executor=adapter(role="EXECUTE",role_job_id=102,
                trusted_collection=shards.manifest(self.expected["candidate_sha"],self.expected["candidate_tree_sha"],NODES),**common)
        self.assertEqual(calls,["collected.json","collected.json","executed.json"])
        for result,job,count in ((collector,101,1),(executor,102,2)):
            self.assertEqual(result["role_job_id"],job)
            self.assertEqual(result["runtime_binding_sha256"],profile.runtime_binding_sha256)
            self.assertEqual(result["cp311_launch_contract_sha256"],profile.contract_sha256)
            self.assertEqual(result["cp311_launches_drained_sealed"],count)
            self.assertFalse(result["release_authority"])
            self.assertFalse(result["physical_custody_certified"])

    def test_cp311_phase_refuses_unproven_drain_no_fallback_or_partial_receipt(self):
        profile=self._cp311_profile_fixture()
        with patch.object(runner,"_run_pytest") as launch:
            for opts in ({"launch_profile":profile,"role_job_id":102},
                         {"launch_profile":profile,"namespace_tool_pins":dict(INERT_NAMESPACE_PINS)},
                         {"role_job_id":102,"namespace_tool_pins":dict(INERT_NAMESPACE_PINS)}):
                with self.subTest(opts=opts),self.assertRaises(runner.RunnerHold):
                    self.run_phase(**opts)
            launch.assert_not_called()
        for defect in ("plain-zero","wrong-contract","second-plain-zero"):
            calls=[]
            with self.subTest(defect=defect),patch.object(namespace,"verify_tools"),patch.object(
                    namespace,"run",side_effect=self._fake_cp311_namespace(profile,calls,defect)),self.assertRaises(runner.RunnerHold):
                self.run_phase(launch_profile=profile,role_job_id=102,namespace_tool_pins=dict(INERT_NAMESPACE_PINS))
            self.assertEqual(len(calls),2 if defect=="second-plain-zero" else 1)
            self.assertEqual(list(self.evidence.iterdir()),[])


if __name__ == "__main__":
    unittest.main()
