"""Exact typed relay tests for both adapters; mocks do not run extra suites."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import rc6_ci_shard_schedule_diagnostic as diag
from scripts import rc6_ci_source_product as src
from scripts import porota_ci as image

SHA, TREE, IMAGE = "a"*40, "b"*40, "sha256:"+"c"*64
IDENTITY = {"source_sha": SHA, "source_tree": TREE, "image_id": IMAGE}


def timing():
    ticks = iter(i*13_000_000+123_456 for i in range(80))
    observation = diag.ShardScheduleDiagnostic(16, 2, scheduler="DYNAMIC_FIFO", clock_ns=ticks.__next__)
    observation.dispatch()
    for i in range(16):
        observation.claimed(i, i % 2)
        observation.returned(i)
    observation.join()
    return observation.report()


def typed_line(report):
    return diag.PREFIX + json.dumps(report, sort_keys=True, separators=(",", ":"))


def canonical():
    return {**IDENTITY, "schema": "porota.code-tests.v1", "status": "PASS",
            "runner_mode": "GOVERNED_EXACT_PRIVATE_SHARDS", "worker_isolation": "PRIVATE_CHECKOUT_PER_WORKER",
            "cgroup_oom_status": "NO_OOM_KILL_EVENT_OBSERVED", "cgroup_oom_kill_delta": 0,
            "execution_workers": 2, "shards": 16, "collected": 16, "executed": 16,
            "failed": 0, "errors": 0, "skipped": 0}


def quorum():
    return {"status": "GREEN_QUORUM_OFFLINE_ONLY", "source_sha": SHA, "source_tree_sha": TREE,
            "shards": 16, "execution_workers": 2, "ci_activated": False, "automatic_go": False,
            "runtime_authority": False, "discovered": 16, "executed": 16, "globally_discovered": 16,
            "retired": [], "retired_testcases": 0, "collection_sha256": "a"*64,
            "worker_isolation": "PRIVATE_CHECKOUT_PER_WORKER",
            "phase_elapsed_ms": {"collect": 2, "parallel_test": 700, "quorum": 1},
            "sdk_partition": {"schema": "rc6.ci.sdk-partition.v1",
                              "policy_sha256": "b"*64, "active_collection_sha256": "c"*64,
                              "archive_collection_sha256": "d"*64, "focused_archive_sha256": "e"*64,
                              "active_collected_executed": 12, "archive_collected_executed": 4,
                              "focused_archive_collected_executed": 3,
                              "discovery_scope_verified": "ARCHIVE_DISCOVERY_ONLY",
                              "active_scope_verified": "SDK_ABSENT",
                              "archive_scope_verified": "PINNED_OFFHOST_OVERLAY_ONLY"}}


class RelayTest(unittest.TestCase):
    def test_typed_report_exact_keys_intervals_counts_and_no_authority(self):
        report = timing()
        self.assertEqual(diag.parse_source_capture(typed_line(report)+"\n", expected_lanes=2), report)
        for mutate in (
            lambda row: row.update(private_payload="SECRET"),
            lambda row: row.update(automatic_go=True),
            lambda row: row.update(lane_count=4),
            lambda row: row.update(scheduler="FIXED_STRIDE"),
            lambda row: row.update(shard_count=15),
            lambda row: row["shards"][0].update(shard_index=1),
            lambda row: row["shards"][0].update(queue_wait_ms=-1),
            lambda row: row["shards"][0].update(lane=3),
            lambda row: row["shards"][1].update(wall_elapsed_ms=9999999),
            lambda row: row["lanes"][0].update(busy_wall_ms=9999999),
            lambda row: row.update(critical_tail_ms=True),
        ):
            invalid = deepcopy(report)
            mutate(invalid)
            self.assertIsNone(diag.parse_line(typed_line(invalid), expected_lanes=2))
        self.assertIsNone(diag.parse_line(diag.PREFIX+'{"schema":"x","schema":"y"}', expected_lanes=2))
        self.assertIsNone(diag.parse_source_capture("RAW\n"+typed_line(report), expected_lanes=2))
        self.assertIsNone(diag.parse_source_capture(typed_line(report)+"\n"+typed_line(report), expected_lanes=2))
        self.assertIsNone(diag.parse_source_capture("x"*9000, expected_lanes=2))

    def test_same_image_relay_rejects_extra_line_duplicate_receipt_wrong_identity_or_oom(self):
        report, receipt = timing(), canonical()
        encoded = json.dumps(receipt, sort_keys=True)
        line = typed_line(report)
        def parse(capture, expected=encoded, **changes):
            return diag.parse_image_capture(capture, expected, **({"source_sha": SHA,
                "source_tree": TREE, "image_id": IMAGE} | changes))
        self.assertEqual(parse(line+"\n"+encoded+"\n"), report)
        for captured in (line+"\n"+line+"\n"+encoded, "PRIVATE\n"+line+"\n"+encoded,
                         line+"\n"+encoded+"\nPRIVATE", encoded, line, "PRIVATE"):
            self.assertIsNone(parse(captured))
        self.assertIsNone(parse(line+"\n"+encoded, source_tree="f"*40))
        self.assertIsNone(parse(line+"\n"+encoded, expected=encoded+"\n"+encoded))
        self.assertIsNone(parse(line+"\n"+encoded, expected=json.dumps(receipt, indent=None,separators=(",", ":"))))
        corrupt = dict(receipt, cgroup_oom_kill_delta=1)
        bad = json.dumps(corrupt)
        self.assertIsNone(parse(line+"\n"+bad, expected=bad))
        changed = dict(receipt, image_id="sha256:"+"f"*64)
        self.assertIsNone(parse(line+"\n"+json.dumps(changed)))
        duplicate = encoded[:-1]+', "status":"PASS"}'
        self.assertIsNone(parse(line+"\n"+duplicate, expected=duplicate))

    def test_workflow_consumer_only_typed_line_and_safe_unverified_without_raw_capture(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            receipt = root/"code.json"
            raw = root/"code.log"
            receipt.write_text(json.dumps(canonical())+"\n")
            raw.write_text(typed_line(timing())+"\n"+receipt.read_text())
            args = ["--extract-image-log", str(raw), "--receipt", str(receipt), "--source-sha", SHA,
                    "--source-tree", TREE, "--image-id", IMAGE]
            for valid in (True, False):
                if not valid:
                    raw.write_text("PRIVATE_CAPTURE\n"+raw.read_text())
                emitted = io.StringIO()
                with redirect_stdout(emitted):
                    self.assertEqual(diag.main(args), 0)
                value = emitted.getvalue()
                self.assertNotIn("PRIVATE_CAPTURE", value)
                self.assertEqual(len(value.splitlines()), 1)
                if valid:
                    self.assertEqual(diag.parse_line(value.rstrip("\n"), expected_lanes=2), timing())
                else:
                    self.assertEqual(value.strip(), diag.UNVERIFIED)
            alias = root/"alias"
            alias.symlink_to(raw)
            self.assertEqual(diag._read_private_capture(alias), "")

    def test_source_green_relays_one_typed_line_only_after_original_verify(self):
        baseline = {"schema": "rc6.source-product-regression.v1", "status": "SOURCE_ONLY_GREEN"}
        valid = typed_line(timing())+"\n"
        for capture, expected in ((valid, valid.strip()), ("PRIVATE\n"+valid, diag.UNVERIFIED),
                                  ("", diag.UNVERIFIED), (valid+valid, diag.UNVERIFIED)):
            with self.subTest(capture_type=bool(capture)), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                fake = SimpleNamespace(returncode=0, stdout='RC6_PARALLEL_PILOT={}\n', stderr=capture)
                emit = io.StringIO()
                with patch.object(src, "preflight", return_value=root), \
                        patch.object(src, "observed_source_capacity", return_value=(2, 8*1024**3)), \
                        patch.object(src, "quiet", return_value=fake) as call, \
                        patch.object(src, "verify_receipt", return_value=baseline) as proof, redirect_stderr(emit):
                    result = src.run(root, SHA, TREE)
                self.assertIs(result, baseline)
                self.assertEqual(call.call_count, 1)
                self.assertIn("--schedule-diagnostic", call.call_args.args[1])
                self.assertEqual(proof.call_count, 1)
                self.assertEqual(emit.getvalue().strip(), expected)
                self.assertNotIn("PRIVATE", emit.getvalue())

    def test_source_invalid_canonical_receipt_never_emits_timing(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            fake = SimpleNamespace(returncode=0, stdout='RC6_PARALLEL_PILOT={}\n', stderr=typed_line(timing()))
            emit = io.StringIO()
            with patch.object(src, "preflight", return_value=root), \
                    patch.object(src, "observed_source_capacity", return_value=(2, 8*1024**3)), \
                    patch.object(src, "quiet", return_value=fake), \
                    patch.object(src, "verify_receipt", side_effect=src.SourceProductRed("QUORUM_INVALID")), redirect_stderr(emit):
                with self.assertRaises(src.SourceProductRed):
                    src.run(root, SHA, TREE)
            self.assertEqual(emit.getvalue(), "")

    def test_same_image_adapter_diagnostic_optional_and_zero_oom_remains_mandatory(self):
        results = []
        for observed, oom, expected in (
                ([timing()], [3, 3], typed_line(timing())),
                ([dict(timing(), private="PRIVATE")], [3, 3], diag.UNVERIFIED),
                ([], [3, 3], diag.UNVERIFIED),
                ([timing(), timing()], [3, 3], diag.UNVERIFIED),
                ([timing()], [3, 4], ""),
        ):
            with self.subTest(oom=oom, observations=len(observed)), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                output = root/"receipt.json"
                def run(*args, **kwargs):
                    self.assertEqual(kwargs["shard_count"], 16)
                    self.assertEqual(kwargs["max_workers"], 2)
                    self.assertTrue(kwargs["governed_concurrent"])
                    for value in observed:
                        kwargs["schedule_diagnostic"](value)
                    return quorum()
                emitted = io.StringIO()
                with patch.object(image, "_image_worker_count", return_value=2), \
                        patch.object(image, "_cgroup_oom_kills", side_effect=oom), \
                        patch("scripts.rc6_ci_parallel_runner.run", side_effect=run) as pilot, \
                        patch("scripts.porota_release.verify_managed_ci_receipt", return_value={"fixture": True}), \
                        redirect_stderr(emitted):
                    result = image._governed_serial_shard_tests(root, output, IDENTITY, {}, managed_ci={"fixture": True})
                self.assertEqual(pilot.call_count, 1)
                self.assertEqual(json.loads(output.read_text()), result)
                self.assertNotIn("schedule_diagnostic", result)
                self.assertEqual(emitted.getvalue().strip(), expected)
                self.assertNotIn("PRIVATE", emitted.getvalue().replace("PRIVATE_CHECKOUT_PER_WORKER", ""))
                if oom[0] == oom[1]:
                    self.assertEqual(result["status"], "PASS")
                    results.append(result)
                else:
                    self.assertEqual(result["status"], "FAIL")
                    self.assertEqual(result["runner_phase"], "GOVERNED_SHARD_QUORUM_REJECTED")
        self.assertTrue(all(result == results[0] for result in results))


if __name__ == "__main__":
    unittest.main()
