"""PPI budget contract regressions; no broker, SDK, or host access."""

from copy import deepcopy
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from rc6_dynamic_universe.promotion import DEFAULT_POLICY, RuntimeCapacityController
from rc6_ppi_global_budget import RuntimePPIBudget


class ArbiterDeadlineContract(unittest.TestCase):
    def test_bounded_capacity_lookup_uses_supported_controller_signature(self):
        with tempfile.TemporaryDirectory(prefix="rc6-ppi-deadline-") as directory:
            database = Path(directory) / "paper.sqlite"
            controller = RuntimeCapacityController(
                database, environ={}, policy=deepcopy(DEFAULT_POLICY))
            budget = RuntimePPIBudget(database, controller)
            self.assertIsNone(budget._current(
                priority="DISCOVERY", deadline=time.monotonic() + 1))
            self.assertFalse(budget.path.exists())

    def test_controller_accepts_absolute_deadline_without_promoting_off_policy(self):
        controller = RuntimeCapacityController(environ={}, policy=deepcopy(DEFAULT_POLICY))
        state = controller.state(deadline=time.monotonic() + 1)
        self.assertEqual(state["status"], "OFF_BASELINE")
        self.assertFalse(state["production_limits_modified"])

    def test_retired_controller_never_calls_open_position_snapshot_or_resolver(self):
        with tempfile.TemporaryDirectory(prefix="rc6-ppi-opened-") as directory:
            database = Path(directory) / "paper.sqlite"
            policy = deepcopy(DEFAULT_POLICY)
            policy["mode"] = "APPROVED"
            controller = RuntimeCapacityController(
                database, environ={}, policy=policy)
            cutoff = time.monotonic() + 0.25
            with patch("rc6_dynamic_universe.promotion.resolve_capacity_policy",
                       return_value={"status": "APPROVED_DYNAMIC"}) as resolve, \
                 patch("rc6_ppi_global_budget.supervisable_position_count",
                       return_value=None) as opened:
                state = controller.state(deadline=cutoff)
            resolve.assert_not_called()
            opened.assert_not_called()
            self.assertEqual(state["status"], "BASELINE_FAIL_CLOSED")
            self.assertEqual(state["reason_codes"], ["CAPACITY_PROVENANCE_UNVERIFIED"])

    def test_uninitialized_exit_observation_reports_missing_budget_not_internal_typeerror(self):
        with tempfile.TemporaryDirectory(prefix="rc6-ppi-exit-") as directory:
            database = Path(directory) / "paper.sqlite"
            controller = RuntimeCapacityController(
                database, environ={}, policy=deepcopy(DEFAULT_POLICY))
            budget = RuntimePPIBudget(database, controller)
            observed = budget.observe_exit_round(
                elapsed_seconds=0, deadline_seconds=2, failures=0)
            self.assertEqual(observed["status"], "BASELINE_NOT_MEASURED")
            self.assertIsNone(observed["lower_suspended"])
            self.assertFalse(budget.path.exists())


if __name__ == "__main__":
    unittest.main()


def test_injected_retired_capacity_never_creates_wire_lease_or_reads_report(tmp_path):
    from types import SimpleNamespace
    from rc6_ppi_global_budget import BudgetBackpressure
    import pytest
    state = {"status": "APPROVED_DYNAMIC", "mode": "APPROVED"}
    controller = SimpleNamespace(
        state=lambda *_a, **_kw: state, environ={}, input_paths=[],
        shadow_report=lambda: pytest.fail("retired report reader invoked"))
    budget = RuntimePPIBudget(tmp_path / "paper.sqlite", controller)
    with pytest.raises(BudgetBackpressure, match="CAPACITY_RETIRED_MODE"):
        budget._current(priority="DISCOVERY")
    with pytest.raises(BudgetBackpressure, match="CAPACITY_RETIRED_MODE"):
        budget._current(priority="EXIT_CRITICAL")
    assert budget.budget is None and not budget.path.exists()
