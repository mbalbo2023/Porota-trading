"""Regression checks for A386 independent scheduled-event evidence."""

import importlib.util
import pathlib
import unittest
from datetime import datetime, timezone


SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "rc6_a386_schedule_canary.py"
WORKFLOW = pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "rc6-a386-schedule-canary-readonly.yml"
SPEC = importlib.util.spec_from_file_location("rc6_a386_schedule_canary", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


def context(event="schedule", expr=module.EXPECTED_CRON, ref="refs/heads/main", attempt="1"):
    return {
        "GITHUB_EVENT_NAME": event,
        "GITHUB_EVENT_SCHEDULE": expr,
        "GITHUB_REF": ref,
        "GITHUB_SHA": "a" * 40,
        "GITHUB_REPOSITORY": "mbalbo2023/Porota-trading",
        "GITHUB_RUN_ATTEMPT": attempt,
        "GITHUB_RUN_ID": "41512345678",
    }


class ScheduleCanaryTest(unittest.TestCase):
    NOW = datetime(2026, 11, 2, 19, 23, tzinfo=timezone.utc)

    def test_genuine_first_attempt_schedule_is_only_positive(self):
        receipt = module.derive_receipt(context(), self.NOW)
        self.assertEqual(receipt["classification"], "NATIVE_SCHEDULE_EVENT_SEEN")
        self.assertTrue(receipt["native_schedule_event"])
        self.assertEqual(receipt["market_watch_scheduler_recovered"], "NO_VERIFICADO")
        self.assertEqual(receipt["paper_runtime"], "NO_VERIFICADO")
        self.assertEqual(receipt["real_orders_sent"], "NO_VERIFICADO")
        self.assertEqual(0, receipt["observed_after_latest_nominal_seconds"])
        self.assertTrue(receipt["native_event_inside_cadence_grace"])
        self.assertFalse(receipt["observation_time_is_run_creation_time"])

    def test_manual_push_and_pr_never_prove_schedule(self):
        for event in ("workflow_dispatch", "push", "pull_request"):
            with self.subTest(event=event):
                receipt = module.derive_receipt(context(event=event), self.NOW)
                self.assertEqual(receipt["classification"], "DIAGNOSTIC_EVENT_ONLY")
                self.assertFalse(receipt["native_schedule_event"])
                self.assertIsNone(receipt["event_schedule"])
                self.assertIsNone(receipt["observed_after_latest_nominal_seconds"])
                self.assertFalse(receipt["native_event_inside_cadence_grace"])

    def test_schedule_ref_cron_and_attempt_fail_closed(self):
        cases = (
            {"expr": "23 * * * 1-5"},
            {"ref": "refs/heads/branch"},
            {"attempt": "2"},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                receipt = module.derive_receipt(context(**kwargs), self.NOW)
                self.assertEqual(receipt["classification"], "INVALID_NATIVE_SCHEDULE_CONTEXT")
                self.assertFalse(receipt["native_schedule_event"])
                self.assertIsNone(receipt["observed_after_latest_nominal_seconds"])

    def test_delayed_run_is_not_recast_as_absent(self):
        late = datetime(2026, 11, 2, 23, 30, tzinfo=timezone.utc)
        receipt = module.derive_receipt(context(), late)
        self.assertTrue(receipt["native_schedule_event"])
        self.assertFalse(receipt["observed_utc_in_nominal_window"])
        self.assertEqual(5820, receipt["observed_after_latest_nominal_seconds"])
        self.assertFalse(receipt["native_event_inside_cadence_grace"])
        self.assertEqual("NO_VERIFICADO", receipt["market_watch_scheduler_recovered"])

    def test_real_nov02_canary_observed_next_utc_day_is_late_not_recovery(self):
        """A386 #41562409691 observed 01:51Z; script cannot infer created_at."""
        observed = datetime(2026, 11, 3, 1, 51, 12, tzinfo=timezone.utc)
        receipt = module.derive_receipt(context(), observed)
        self.assertTrue(receipt["native_schedule_event"])
        self.assertEqual("NATIVE_SCHEDULE_EVENT_SEEN", receipt["classification"])
        self.assertEqual(14292, receipt["observed_after_latest_nominal_seconds"])
        self.assertFalse(receipt["native_event_inside_cadence_grace"])
        self.assertFalse(receipt["observation_time_is_run_creation_time"])
        self.assertEqual("NO_VERIFICADO", receipt["market_watch_scheduler_recovered"])

    def test_nominal_grace_boundary_is_explicit_and_independent(self):
        within = module.derive_receipt(context(), datetime(
            2026, 11, 2, 13, 35, tzinfo=timezone.utc))
        beyond = module.derive_receipt(context(), datetime(
            2026, 11, 2, 13, 35, 1, tzinfo=timezone.utc))
        self.assertEqual(720, within["observed_after_latest_nominal_seconds"])
        self.assertTrue(within["native_event_inside_cadence_grace"])
        self.assertEqual(721, beyond["observed_after_latest_nominal_seconds"])
        self.assertFalse(beyond["native_event_inside_cadence_grace"])

    def test_reject_bad_repo_id_and_metadata(self):
        for key, value in (
            ("GITHUB_REPOSITORY", "wrong/repo"),
            ("GITHUB_SHA", "invalid"),
            ("GITHUB_RUN_ATTEMPT", "0"),
            ("GITHUB_EVENT_NAME", "invented"),
            ("GITHUB_RUN_ID", "1\nTOKEN"),
        ):
            with self.subTest(key=key):
                ctx = context()
                ctx[key] = value
                with self.assertRaises(ValueError):
                    module.derive_receipt(ctx, self.NOW)

    def test_workflow_is_isolated_and_safe(self):
        data = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("'23,53 13-21 * * 1-5'", data)
        self.assertIn("permissions:\n  contents: read", data)
        self.assertIn("workflow_dispatch:", data)
        self.assertIn("pull_request:", data)
        self.assertIn("upload-artifact@v4", data)
        for forbidden in ("secrets.", "sudo", "ssh ", "curl ", "sqlite", "PPI_WATCH", "DO_HOST", "github.rest", "repository_dispatch"):
            self.assertNotIn(forbidden, data)

    def assert_canonical_block(self, data, key, expected):
        # The canary itself uses the stdlib only: check the canonical
        # indentation explicitly; the repository authority guard performs the
        # full YAML parse, duplicate-key and permission validation.
        lines = data.splitlines()
        headers = [i for i, line in enumerate(lines)
                   if line.startswith((key + ":", "'" + key + "':", '"' + key + '":'))]
        self.assertEqual(len(headers), 1, key + " must have one canonical block")
        self.assertEqual(lines[headers[0]], key + ":")
        body = []
        for line in lines[headers[0] + 1:]:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if not line.startswith(" "):
                break
            body.append(line.rstrip())
        self.assertEqual(body, expected, key + " authority must not expand")

    def assert_workflow_isolated_and_safe(self, data):
        self.assert_canonical_block(data, "on", [
            "  schedule:",
            "    - cron: '" + module.EXPECTED_CRON + "'",
            "  workflow_dispatch:",
        ])
        self.assert_canonical_block(data, "permissions", ["  contents: read"])
        self.assertIn("upload-artifact@v4", data)
        for forbidden in ("secrets.", "sudo", "ssh ", "curl ", "sqlite", "PPI_WATCH", "DO_HOST", "github.rest", "repository_dispatch"):
            self.assertNotIn(forbidden, data)

    def test_current_workflow_is_isolated_and_safe(self):
        # PR fanout was intentionally retired. Push/PR receipts are still
        # defensive diagnostic classifications, not workflow triggers.
        self.assert_workflow_isolated_and_safe(WORKFLOW.read_text(encoding="utf-8"))

    def test_workflow_rejects_trigger_reintroduction(self):
        data = WORKFLOW.read_text(encoding="utf-8")
        for event in ("pull_request", "pull_request_target", "push", "workflow_call", "repository_dispatch"):
            with self.subTest(event=event):
                mutated = data.replace("  workflow_dispatch:", "  workflow_dispatch:\n  " + event + ":", 1)
                self.assertNotEqual(mutated, data)
                with self.assertRaises(AssertionError):
                    self.assert_workflow_isolated_and_safe(mutated)

    def test_workflow_rejects_changed_schedule_or_missing_dispatch(self):
        data = WORKFLOW.read_text(encoding="utf-8")
        for mutated in (
            data.replace(module.EXPECTED_CRON, "* * * * *", 1),
            data.replace("  workflow_dispatch:", "  # workflow_dispatch:", 1),
            data + "\non: [pull_request]\n",
        ):
            self.assertNotEqual(mutated, data)
            with self.subTest(mutation=mutated.splitlines()[-1]):
                with self.assertRaises(AssertionError):
                    self.assert_workflow_isolated_and_safe(mutated)

    def test_workflow_rejects_write_permission(self):
        data = WORKFLOW.read_text(encoding="utf-8")
        for mutated in (
            data.replace("contents: read", "contents: write", 1),
            data.replace("contents: read", "contents: read\n  actions: write", 1),
        ):
            self.assertNotEqual(mutated, data)
            with self.assertRaises(AssertionError):
                self.assert_workflow_isolated_and_safe(mutated)

    def test_a386_successor_pin_retains_historical_selector(self):
        from hashlib import sha256
        from scripts import rc6_main_ci_scope as scope
        from scripts.rc6_control_selector_identity import selectors
        name = "tests/test_rc6_a386_schedule_canary.py"
        raw = pathlib.Path(__file__).read_bytes()
        old_sha, current_sha = scope._A386_MIXED_CONTROL_SOURCE_PIN
        self.assertNotEqual(old_sha, current_sha)
        self.assertEqual(sha256(raw).hexdigest(), current_sha)
        historical = name + "::ScheduleCanaryTest::test_workflow_is_isolated_and_safe"
        current = name + "::ScheduleCanaryTest::test_current_workflow_is_isolated_and_safe"
        definitions = selectors(name, raw)
        self.assertEqual(definitions[historical],
                         "0cb74d22b37f1feca24b194ad0f2f253853c615d80e8dd295724bb252ab1c1a1")
        self.assertIn(historical, scope._HISTORICAL_WORKFLOW_CASES)
        self.assertNotIn(current, scope._HISTORICAL_WORKFLOW_CASES)
        self.assertIn(current, definitions)
        self.assertFalse(scope.mixed_control_bytes_match(name, raw, raw))

    def test_current_native_loader_excludes_only_immutable_historical_selector(self):
        loader = unittest.TestLoader()
        all_cases = loader.loadTestsFromTestCase(ScheduleCanaryTest)
        all_ids = {case.id() for case in all_cases}
        current = _current_native_suite(all_cases)
        historical = ScheduleCanaryTest(_HISTORICAL_METHOD).id()
        self.assertEqual({case.id() for case in current}, all_ids - {historical})
        self.assertEqual(len(list(current)), len(all_ids) - 1)

    def test_current_native_loader_rejects_missing_or_duplicate_historical_selector(self):
        loader = unittest.TestLoader()
        all_cases = loader.loadTestsFromTestCase(ScheduleCanaryTest)
        only_current = unittest.TestSuite(case for case in all_cases
                                          if case._testMethodName != _HISTORICAL_METHOD)
        duplicate = unittest.TestSuite([all_cases, ScheduleCanaryTest(_HISTORICAL_METHOD)])
        for invalid in (only_current, duplicate):
            with self.assertRaisesRegex(ValueError, "A386_HISTORICAL_SELECTOR_PARTITION"):
                _current_native_suite(invalid)


# The prior PR-trigger assertion remains byte-identical for replay in the
# immutable historical checkout; current CI delegates that exact selector
# there. The native A386 unittest command has no pytest partition hook, so
# it must explicitly test the CURRENT scope and preserve every other case.
_HISTORICAL_METHOD = "test_workflow_is_isolated_and_safe"


def _current_native_suite(standard_tests):
    def flatten(suite):
        for case in suite:
            if isinstance(case, unittest.TestSuite):
                yield from flatten(case)
            else:
                yield case

    cases = list(flatten(standard_tests))
    historical = [case for case in cases if type(case) is ScheduleCanaryTest
                  and case._testMethodName == _HISTORICAL_METHOD]
    ids = [case.id() for case in cases]
    current_id = ScheduleCanaryTest("test_current_workflow_is_isolated_and_safe").id()
    if len(historical) != 1 or len(ids) != len(set(ids)) or ids.count(current_id) != 1:
        raise ValueError("A386_HISTORICAL_SELECTOR_PARTITION")
    return unittest.TestSuite(case for case in cases if case is not historical[0])


def load_tests(loader, standard_tests, pattern):
    return _current_native_suite(standard_tests)


if __name__ == "__main__":
    unittest.main()
