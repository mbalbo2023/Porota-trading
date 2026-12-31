"""The pending-FCI child must inherit the health-service monotonic budget."""
from contextlib import nullcontext, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import porota_rootless_jobs as jobs
from scripts import porota_rootless_host as host
from scripts import rc6_iol_observation_collect as collector
from scripts import rc6_source_cycle_dispatch as dispatch
import rc6_iol_family_reference as family

AT = datetime(2026, 12, 28, 12, 45, tzinfo=timezone.utc)
HEALTH = {"source": "IOL_REST", "result": "AUTHENTICATED", "exit_code": 0}
DUE = {"due": True, "status": "DUE", "reason": "FCI_PAPER_EXACT_VALUATION_DUE"}
MARKER = ("IOL_FUND_COLLECTION=UPDATED CALLS=2 OAUTH=0 STEPS=1 OBSERVED=1 "
          "UNAVAILABLE=0 NAV_VALUES=1 REMAINING=1 REASON=FCI_NATIVE_STEP_OBSERVED "
          "CHECKED_AT=2026-12-28T12:45:00+00:00\n")


class Clock:
    def __init__(self, second=100):
        self.second = second

    def time(self):
        return self.second

    def ns(self):
        return int(self.second * 1_000_000_000)

    def advance(self, amount):
        self.second += amount


class PendingBudget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.identity = SimpleNamespace(state=self.root / "state")
        self.current = {"source_sha": "a"*40, "image_id": "sha256:"+"b"*64,
                        "market_provider": "IOL_REST", "database": {"real_orders_sent": 0},
                        "roles": {"observer": "observer"}}
        self.clock = Clock()
        self.manager = Mock()
        self.manager.check_role.side_effect = self.check_role
        self.manager.docker.command_result.side_effect = self.execute
        self.dispatched = []
        self.delivery_delay = 0
        self.role_delay = 2
        self.outcome = 0
        self.child_delay = 2
        self.custody = self.root / "custody"

    def check_role(self, *args):
        self.clock.advance(self.role_delay)
        return {"State": {"Running": True}}

    def execute(self, *args, timeout):
        env = next(arg for arg in args if arg.startswith("POROTA_IOL_COLLECTOR_DISPATCH="))
        envelope = env.partition("=")[2]
        self.dispatched.append((self.clock.time(), timeout, envelope))
        self.clock.advance(self.delivery_delay)
        options = SimpleNamespace(oauth_health=False, verify_rest=False, funds_only=True,
                                  pending_funds_only=True, max_fund_steps=8)
        output = StringIO()
        with patch.dict(os.environ, {"POROTA_IOL_COLLECTOR_DISPATCH": envelope}), \
             patch.object(collector, "_CUSTODY", self.custody), \
             patch.object(collector, "monotonic_ns", self.clock.ns), \
             patch.object(collector.signal, "signal"), patch.object(collector.signal, "setitimer"), \
             patch.object(collector, "collect_funds", side_effect=self.child) as work, redirect_stdout(output):
            result = collector._run_collector(options)
        if result == 0:
            work.assert_called_once_with(max_steps=8, pending_only=True)
        return subprocess.CompletedProcess(args, result, stdout=output.getvalue())

    def child(self, *, max_steps, pending_only):
        self.assertTrue(pending_only)
        self.assertEqual(max_steps, 8)
        self.clock.advance(self.child_delay)
        print(MARKER, end="")
        return self.outcome

    def health(self, *args, **kwargs):
        self.clock.advance(15)
        return HEALTH

    def reference(self, *args, **kwargs):
        self.clock.advance(6)
        return {"status": "STAGED_REVIEW_REQUIRED"}

    def run_service(self, *, preflight=0):
        def verified(*args):
            self.clock.advance(preflight)
            return self.manager, self.current, {}
        with patch.object(jobs, "monotonic", self.clock.time), \
             patch.object(jobs, "monotonic_ns", self.clock.ns), \
             patch.object(jobs, "scheduler_lock", side_effect=lambda *_: nullcontext()), \
             patch.object(jobs, "verified_host", side_effect=verified), \
             patch.object(jobs, "database_snapshot", return_value=self.current["database"]), \
             patch.object(jobs, "run_iol_job", side_effect=self.health), \
             patch.object(jobs, "run_reference_renewal", side_effect=self.reference), \
             patch.object(jobs, "run_paper_revalidation", return_value=None), \
             patch.object(dispatch, "phase_status", return_value=(False, "OUTSIDE_COLLECTOR_WINDOW")), \
             patch.object(dispatch, "source_cycle_lock", side_effect=lambda *_: nullcontext()), \
             patch.object(family, "fund_daily_read_due", return_value=DUE) as plan:
            result = jobs.run_job(jobs.IOL_HEALTH, root=self.root, identity=self.identity)
        plan.assert_called_once()
        self.assertIs(plan.call_args.kwargs["pending_only"], True)
        self.assertEqual(result["real_orders_sent"], 0)
        return result

    def test_declared_health_reference_and_role_times_reduce_pending_child(self):
        receipt = self.run_service(preflight=4)
        self.assertEqual(receipt["fci_pending_nav"]["state"], "UPDATED")
        self.assertEqual(receipt["fci_pending_nav"]["remaining"], 1)
        self.assertEqual(receipt["fci_pending_nav"]["oauth_calls"], 0)
        self.assertEqual(self.dispatched, [(127, 28, "127000000000,28")])
        self.assertLessEqual(self.dispatched[0][0] + self.dispatched[0][1], 155)

    def test_exhausted_turn_defers_without_claim_and_next_tick_still_attempts(self):
        first = self.run_service(preflight=34)
        self.assertEqual(first["fci_pending_nav"]["state"], "DEFERRED")
        self.assertEqual(first["fci_pending_nav"]["reason"], "FCI_HEALTH_BUDGET_EXHAUSTED")
        self.assertEqual(self.dispatched, [])
        self.assertFalse(self.custody.exists())
        self.clock.advance(600)
        second = self.run_service()
        self.assertEqual(second["fci_pending_nav"]["state"], "UPDATED")
        self.assertEqual(len(self.dispatched), 1)

    def test_slow_role_inspection_consumes_same_budget_and_never_starts_late(self):
        self.role_delay = 35
        receipt = self.run_service()
        self.assertEqual(receipt["fci_pending_nav"]["state"], "DEFERRED")
        self.assertEqual(self.dispatched, [])

    def test_late_delivery_never_claims_or_runs_child(self):
        self.delivery_delay = 35
        receipt = self.run_service()
        self.assertEqual(receipt["fci_pending_nav"]["state"], "DEFERRED")
        self.assertEqual(receipt["fci_pending_nav"]["reason"], "FCI_OBLIGATION_REFRESH_TIMEOUT")
        self.assertFalse(self.custody.exists())
        self.assertLess(self.dispatched[0][1], self.delivery_delay)

    def test_nonpending_modes_cannot_use_shortened_dispatch_contract(self):
        for pending, budget, steps, expected in ((True, 0, 8, 78), (True, 46, 8, 78),
                                                  (False, 28, 1, 78), (False, 28, 64, 78)):
            with self.subTest(pending=pending, budget=budget, steps=steps):
                options = SimpleNamespace(oauth_health=False, verify_rest=False, funds_only=True,
                                          pending_funds_only=pending, max_fund_steps=steps)
                with patch.dict(os.environ, {"POROTA_IOL_COLLECTOR_DISPATCH": f"{self.clock.ns()},{budget}"}), \
                     patch.object(collector, "emit_failure", return_value=78), \
                     patch.object(collector, "collect_funds") as work:
                    self.assertEqual(collector._run_collector(options), expected)
                    work.assert_not_called()

    def test_actual_docker_timeout_stays_typed_without_renewal_or_false_success(self):
        self.manager.docker.command_result.side_effect = host.docker_failure(("container", "exec"), "TIMEOUT")
        receipt = self.run_service()
        self.assertEqual(receipt["fci_pending_nav"]["state"], "DEFERRED")
        self.assertEqual(receipt["fci_pending_nav"]["reason"], "FCI_OBLIGATION_REFRESH_TIMEOUT")

    def test_success_marker_after_child_deadline_is_never_accepted(self):
        self.child_delay = 34
        receipt = self.run_service()
        self.assertEqual(receipt["fci_pending_nav"]["state"], "DEFERRED")
        self.assertEqual(receipt["fci_pending_nav"]["reason"], "FCI_OBLIGATION_REFRESH_TIMEOUT")
        self.assertTrue((self.custody / "claimed").exists())

    def test_pending_native_collector_keeps_no_renew_and_remaining_obligations(self):
        client = Mock(calls_total=2, calls_oauth=0)
        client.owner_status.return_value = {"authenticated": True}
        observed = {"fci_collection": {"state": "OBSERVED", "symbol": "FUND"},
                    "fci_nav_histories": {"FUND": {"last_read_bar_count": 1}}}
        with patch.object(collector, "writer_root"), \
             patch.dict(os.environ, {"POROTA_IOL_OBSERVATION_MODE": "OBSERVE_ONLY"}), \
             patch.object(collector, "IOLGatewayReferenceClient", return_value=client) as gateway, \
             patch.object(collector, "_publish_asset_evidence"), \
             patch.object(family, "fund_daily_read_due", return_value=DUE), \
             patch.object(family, "collect", return_value=observed) as collect:
            receipt = StringIO()
            with redirect_stdout(receipt):
                self.assertEqual(collector.collect_funds(now=AT, max_steps=8, pending_only=True), 0)
            gateway.assert_called_once_with(collector.DEFAULT_DB, consumer="collector", allow_renew=False)
            self.assertEqual(collect.call_count, 8)
            self.assertTrue(all(call.kwargs["pending_only"] is True for call in collect.call_args_list))
            parsed = jobs.fund_collection_receipt(receipt.getvalue())
            self.assertEqual(parsed["remaining"], 1)
            self.assertEqual(parsed["oauth_calls"], 0)
            self.assertEqual(parsed["observed"], 8)

    def test_role_safety_error_is_not_converted_to_budget_defer(self):
        self.manager.check_role.side_effect = host.Hold("RELEASE_CONTAINER_IDENTITY")
        with self.assertRaisesRegex(host.Hold, "RELEASE_CONTAINER_IDENTITY"):
            self.run_service()
        self.assertEqual(self.dispatched, [])
