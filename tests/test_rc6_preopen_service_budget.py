"""Scheduled PREOPEN child shares the reviewed systemd service budget."""
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import porota_rootless_jobs as jobs
from scripts import porota_rootless_setup as setup
from scripts import rc6_failed_physical_current_metadata as metadata

REPO = Path(__file__).resolve().parents[1]
AT = datetime(2026, 12, 28, 13, 20, 5, tzinfo=timezone.utc)
SERVICE = (REPO / "systemd/porota-preopen-rc6.service").read_text()


class Clock:
    def __init__(self):
        self.seconds = 100
        self.start = AT

    def monotonic(self):
        return self.seconds

    def now(self):
        return self.start + timedelta(seconds=self.seconds - 100)


class ScheduledBudget(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.identity = SimpleNamespace(state=self.root / "state", name="porota", home=self.root / "home")
        self.identity.state.mkdir(mode=0o700)
        self.current = {"source_sha": "a" * 40, "source_tree": "c" * 40,
                        "image_id": "sha256:" + "b" * 64, "attempt": "1-1",
                        "market_provider": "IOL_REST", "database": {"real_orders_sent": 0}}
        self.clock = Clock()
        self.calls = []
        self.mode = "success"
        self.delay = 1
        self.real_timeout = False

    def run_service(self, *, preflight=0):
        clock = self.clock

        class DateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                at = clock.now()
                return at.astimezone(tz) if tz else at.replace(tzinfo=None)

        def verified(*_):
            clock.seconds += preflight
            return Mock(), self.current, {}

        def run(command, **kwargs):
            self.assertEqual(command, ("/usr/bin/python3", "-B",
                             str(self.root / "source/rc6_preopen.py"), "--publish-paper-gate"))
            self.calls.append((clock.seconds, kwargs["timeout"]))
            generated = clock.now().isoformat()
            child = {"schema": "POROTA_RC6_PREOPEN_V3", "phase": "T_MINUS_10",
                     "status": "GREEN", "generated_at_ar": generated, "red_checks": [],
                     "dry_equivalent": False, "read_only": False,
                     "network_order_test_performed": False,
                     "paper_admission_receipt": {"status": "GO_PAPER_SCALPING",
                         "candidate_sha": self.current["source_sha"], "trade_day_ar": "2026-12-28"}}
            if self.real_timeout:
                # The transport actually times out a harmless temporary
                # Python child; it has no access to the actual RC6 source.
                return subprocess.run((sys.executable, "-c",
                                       "import time; print('partial', flush=True); time.sleep(5)"),
                                      **kwargs)
            kwargs["stdout"].write(json.dumps(child).encode())
            if self.mode == "timeout":
                clock.seconds += kwargs["timeout"]
                raise subprocess.TimeoutExpired("untrusted private path", kwargs["timeout"])
            clock.seconds += self.delay
            return subprocess.CompletedProcess(command, 0)

        with patch.object(jobs, "monotonic", clock.monotonic), \
             patch.object(jobs, "datetime", DateTime), \
             patch.object(jobs, "scheduler_lock", side_effect=lambda *_: nullcontext()), \
             patch.object(jobs, "verified_host", side_effect=verified), \
             patch.object(jobs, "source_directory", return_value=self.root / "source"), \
             patch.object(jobs, "host_job_environment", return_value={"POROTA_RUNTIME_BACKEND": "ROOTLESS"}), \
             patch.object(jobs, "database_snapshot", return_value=self.current["database"]):
            return jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity, run=run)

    def diagnostic(self):
        return json.loads((self.identity.state / jobs.PREOPEN_T10_FILE).read_text())

    def assert_unverified(self, receipt, expected_signature, code):
        self.assertEqual(receipt["state"], "BLOQUEADO")
        self.assertEqual(receipt["failure_signature"], expected_signature)
        self.assertEqual(receipt["real_orders_sent"], 0)
        self.assertEqual(receipt["exit_code"], 1)
        self.assertEqual(receipt["child_exit_code"], code)
        recorded = self.diagnostic()
        self.assertEqual(recorded["state"], "NO_VERIFICADO")
        self.assertEqual(recorded["reason"], "PREOPEN_CHILD_RECEIPT_UNVERIFIED")
        self.assertNotIn("admission_result", recorded)
        self.assertNotIn("generated_at", recorded)
        self.assertEqual(recorded["source_sha"], self.current["source_sha"])
        self.assertEqual(recorded["source_tree"], self.current["source_tree"])
        self.assertEqual(recorded["image_id"], self.current["image_id"])
        self.assertEqual(recorded["attempt"], self.current["attempt"])
        projected = metadata.t10_projection((self.identity.state / jobs.PREOPEN_T10_FILE).read_bytes(),
                                           self.current, self.clock.now().isoformat())
        self.assertEqual(projected["state"], "PERSISTED_SCHEDULED_T10_METADATA_CONTRACT_ONLY")
        self.assertEqual(projected["receipt_state"], "NO_VERIFICADO")
        self.assertIs(projected["rearm_authority"], False)
        self.assertIs(projected["t10_revalidated"], False)

    def test_service_fragment_keeps_reviewed_five_minute_budget(self):
        self.assertIn("TimeoutStartSec=5min", SERVICE.splitlines())
        row = {"name": jobs.PREOPEN, "source_fragment": SERVICE.encode(),
               "runtime_properties": {"User": "root"}}
        fragment = setup.SchedulerPlan.fragment(SimpleNamespace(identity=self.identity), row).decode()
        self.assertIn("TimeoutStartSec=5min", fragment.splitlines())
        self.assertIn("scheduler-dispatch.py --unit " + jobs.PREOPEN, fragment)
        self.assertEqual(jobs.PREOPEN_SERVICE_BUDGET_SECONDS, 300)
        timer = (REPO / "systemd/porota-preopen-rc6.timer").read_text().splitlines()
        self.assertIn("OnCalendar=Mon..Fri *-*-* 09:45:00 America/Argentina/Buenos_Aires", timer)
        self.assertIn("OnCalendar=Mon..Fri *-*-* 10:20:00 America/Argentina/Buenos_Aires", timer)

    def test_child_timeout_consumes_preflight_and_reserves_final_receipt(self):
        receipt = self.run_service(preflight=20)
        self.assertEqual(self.calls, [(120, 270)])
        self.assertEqual(receipt["state"], "EXECUTED")
        self.assertEqual(receipt["real_orders_sent"], 0)
        self.assertEqual(self.diagnostic()["admission_result"], "GO_PAPER_SCALPING")
        projected = metadata.t10_projection((self.identity.state / jobs.PREOPEN_T10_FILE).read_bytes(),
                                           self.current, self.clock.now().isoformat())
        self.assertEqual(projected["receipt_state"], "GREEN")
        self.assertIs(projected["rearm_authority"], False)

    def test_no_time_remaining_does_not_dispatch_preopen(self):
        receipt = self.run_service(preflight=291)
        self.assertEqual(self.calls, [])
        self.assert_unverified(receipt, "PREOPEN_SERVICE_BUDGET_EXHAUSTED", None)
        self.assertIsNone(self.diagnostic()["exit_code"])

    def test_timeout_discards_partial_output_and_persists_unverified_t10(self):
        self.mode = "timeout"
        receipt = self.run_service(preflight=20)
        self.assert_unverified(receipt, "PREOPEN_CHILD_TIMEOUT", 124)
        self.assertEqual(self.diagnostic()["exit_code"], 124)

    def test_success_returned_after_cumulative_deadline_is_not_green(self):
        self.delay = 271
        receipt = self.run_service(preflight=20)
        self.assert_unverified(receipt, "PREOPEN_SERVICE_BUDGET_EXHAUSTED", 0)
        self.assertEqual(self.diagnostic()["exit_code"], 124)

    def test_t_minus_45_never_claims_scheduled_t10(self):
        self.clock.start = AT - timedelta(minutes=35)
        receipt = self.run_service()
        self.assertEqual(self.calls, [(100, 290)])
        self.assertEqual(receipt["state"], "EXECUTED")
        self.assertFalse((self.identity.state / jobs.PREOPEN_T10_FILE).exists())

    def test_real_subprocess_timeout_keeps_partial_output_out_of_t10_receipt(self):
        self.real_timeout = True
        with patch.object(jobs, "PREOPEN_SERVICE_BUDGET_SECONDS", 2), \
             patch.object(jobs, "PREOPEN_SERVICE_RESERVE_SECONDS", 1):
            receipt = self.run_service()
        self.assertEqual(self.calls, [(100, 1)])
        self.assert_unverified(receipt, "PREOPEN_CHILD_TIMEOUT", 124)
