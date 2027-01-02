"""Sanitized scheduler timing is optional evidence, not a CI verdict."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import rc6_ci_shard_schedule_diagnostic as diag
from scripts import rc6_ci_parallel_runner as runner
from test_rc6_ci_parallel_runner import FakePytest, SHA, TREE, REPO


def clock(values):
    return iter(v * 1_000_000 for v in values).__next__


class TimingContractTest(unittest.TestCase):
    def test_relative_monotonic_exact_tail_and_lane_busy(self):
        observer = diag.ShardScheduleDiagnostic(4, 2, scheduler="DYNAMIC_FIFO",
            clock_ns=clock([10, 20, 21, 22, 25, 26, 30, 31, 34, 40, 43]))
        observer.dispatch()
        observer.claimed(0, 0)
        observer.claimed(1, 1)
        observer.returned(1)
        observer.claimed(2, 1)
        observer.returned(2)
        observer.claimed(3, 1)
        observer.returned(3)
        observer.returned(0)
        observer.join()
        report = observer.report()
        self.assertEqual(report["schema"], diag.SCHEMA)
        self.assertEqual(report["worker_setup_ms"], 10)
        self.assertEqual(report["dispatch_wall_ms"], 23)
        self.assertEqual(report["queue_exhausted_after_ms"], 11)
        self.assertEqual(report["critical_tail_ms"], 9)
        self.assertEqual(report["last_return_after_dispatch_ms"], 20)
        self.assertEqual(report["post_return_join_ms"], 3)
        self.assertEqual(report["shards"][0], {"shard_index": 0, "lane": 0,
            "queue_wait_ms": 1, "returned_after_dispatch_ms": 20, "wall_elapsed_ms": 19})
        self.assertEqual(report["lanes"], [
            {"lane": 0, "shards": 1, "busy_wall_ms": 19, "idle_until_last_return_ms": 0},
            {"lane": 1, "shards": 3, "busy_wall_ms": 10, "idle_until_last_return_ms": 6},
        ])
        self.assertFalse(report["automatic_go"])
        self.assertFalse(report["release_authority"])
        self.assertFalse(report["runtime_authority"])
        self.assertNotIn("test_case", json.dumps(report))

    def test_missing_duplicate_invalid_clock_and_excess_shards_suppress(self):
        missing = diag.ShardScheduleDiagnostic(2, 2, scheduler="FIXED_STRIDE", clock_ns=clock([1, 2, 3]))
        missing.dispatch()
        missing.join()
        self.assertIsNone(missing.report())
        duplicate = diag.ShardScheduleDiagnostic(2, 2, scheduler="DYNAMIC_FIFO", clock_ns=clock([1, 2, 3, 4]))
        duplicate.dispatch()
        duplicate.claimed(0, 0)
        duplicate.claimed(0, 1)
        self.assertIsNone(duplicate.report())
        broken = diag.ShardScheduleDiagnostic(2, 2, scheduler="DYNAMIC_FIFO", clock_ns=lambda: (_ for _ in ()).throw(RuntimeError()))
        self.assertIsNone(broken.report())
        self.assertIsNone(diag.ShardScheduleDiagnostic(17, 2, scheduler="DYNAMIC_FIFO").report())

    def test_clock_reversal_and_overlapping_same_lane_suppress(self):
        for values in ([1, 2, 3, 2, 4, 5, 6], [1, 2, 3, 4, 5, 6, 7]):
            observer = diag.ShardScheduleDiagnostic(2, 2, scheduler="DYNAMIC_FIFO", clock_ns=clock(values))
            observer.dispatch()
            observer.claimed(0, 0)
            observer.claimed(1, 0)
            observer.returned(0)
            observer.returned(1)
            observer.join()
            self.assertIsNone(observer.report())

    def test_sink_failure_never_raises(self):
        observer = diag.ShardScheduleDiagnostic(2, 2, scheduler="DYNAMIC_FIFO", clock_ns=clock([1, 2, 3, 4, 5, 6, 7]))
        observer.dispatch()
        observer.claimed(0, 0)
        observer.claimed(1, 1)
        observer.returned(0)
        observer.returned(1)
        observer.join()
        self.assertIsNotNone(observer.report())
        diag.publish(observer, lambda _: (_ for _ in ()).throw(OSError("private")))

    def test_optional_cli_has_identical_stdout_and_only_typed_stderr(self):
        expected = {"status": "anything"}
        safe = {"schema": diag.SCHEMA, "scope": "OFFHOST_DIAGNOSTIC_ONLY"}
        calls = []
        def run(*args, **kwargs):
            calls.append(kwargs.get("a14_archive"))
            if sink := kwargs.get("schedule_diagnostic"):
                sink(safe)
            return expected.copy()
        args = ["--source-engineering", "--source-sha", SHA, "--source-tree-sha", TREE,
                "--repo", str(REPO), "--shards", "16", "--output-junit", "/not-written"]
        from scripts import rc6_dual_suite_plan as dual
        from scripts import rc6_a14_prior_acquisition as acquisition
        from scripts import rc6_a14_provisioner_supplement as supplement
        # Mocked runner only. Use the committed sanitized parent certificate
        # and the exact real official member as private sibling files. This
        # exercises actual route-input validation, not hosted acquisition.
        observed = []
        with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as work:
            temporary = Path(work).resolve()
            certificate = temporary / Path(acquisition.CERT).name
            certificate.write_bytes((REPO / acquisition.CERT).read_bytes())
            certificate.chmod(0o600)
            member = temporary / supplement.ACQUIRED_MEMBER_NAME
            raw = (REPO / "tests/fixtures/rc6_a14_provisioner_official_member_18441744004.json").read_bytes()
            args += ["--a14-prior-evidence", str(certificate)]
            with patch.object(dual, "source_engineering_retired", return_value=[]), patch.object(runner, "run", run):
                # Missing supplemental sibling remains fail-closed before the runner.
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(runner.main(args), 2)
                self.assertEqual(calls, [])
                member.write_bytes(raw)
                member.chmod(0o600)
                for flag in ([], ["--schedule-diagnostic"]):
                    out, err = io.StringIO(), io.StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        self.assertEqual(runner.main(args + flag), 0)
                    observed.append((out.getvalue(), err.getvalue()))
                self.assertEqual(calls, [certificate, certificate])
        self.assertEqual(observed[0][0], observed[1][0])
        self.assertEqual(observed[0][1], "")
        self.assertTrue(observed[1][1].startswith("RC6_SHARD_SCHEDULE_DIAGNOSTIC="))
        self.assertEqual(json.loads(observed[1][1].split("=", 1)[1]), safe)

    def test_live_mock_quorum_separate_from_timing_and_callback_failure(self):
        nodes = [f"tests/test_ci_stub.py::test_case_{i:02d}" for i in range(32)]
        fake = FakePytest(require_parallel=False, nodes=nodes)
        observed = []
        def copy_worker(repo, target, sha, tree):
            target.mkdir()
            return target
        def sink(report):
            observed.append(report)
            raise OSError("not a verdict")
        with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as work:
            path = Path(work)
            output = path / "combined.xml"
            with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "RUNNER_TEMP": work}), \
                    patch.object(runner, "_invoke", fake), \
                    patch.object(runner, "_private_worker_checkout", side_effect=copy_worker):
                result = runner.run(SHA, TREE, repo=REPO, shard_count=16, max_workers=2,
                                    output_junit=output, governed_concurrent=True, schedule_diagnostic=sink)
            self.assertTrue(output.exists())
        self.assertEqual(result["executed"], len(nodes))
        self.assertEqual(result["status"], "GREEN_QUORUM_OFFLINE_ONLY")
        self.assertNotIn("schedule_diagnostic", result)
        self.assertEqual(len(observed), 1)
        report = observed[0]
        self.assertEqual([row["shard_index"] for row in report["shards"]], list(range(16)))
        self.assertEqual(sum(row["shards"] for row in report["lanes"]), 16)
        self.assertNotIn("test_case", json.dumps(report))
        self.assertNotIn("tests/", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
