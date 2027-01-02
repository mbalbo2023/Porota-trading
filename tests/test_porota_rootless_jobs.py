"""Behavioral tests use explicit fake Docker/systemd, never a host daemon."""
import base64
import fcntl
import threading
import time
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from unittest.mock import patch

import rc6_preopen as preopen
from scripts import porota_rootless_host as host
from scripts import porota_rootless_jobs as jobs
from scripts import porota_rootless_setup as setup
from scripts import rc6_candle_inmarket_evidence as candles


def release_details(sha):
    return {"schema": "rc6.learning-release-refresh.v1", "source": "RC6_RELEASE_EVIDENCE", "release_sha": sha,
            "state": "PARTIAL_SCOPE", "result": "REFRESHED", "exit_code": 0, "real_orders_sent": 0,
            "known_at": "2026-12-08T15:00:00+00:00", "session": "2026-12-04",
            "counterfactual": {"state": "DEFERRED_NOT_DUE", "reason": "CANONICAL_POSTCLOSE_OWNER_ONLY",
                              "calendar_phase_due": False, "calendar_phase_reason": "NON_TRADING_DAY",
                              "latest_complete_session": "2026-12-04", "canonical_window_start": "2026-12-09T18:23:00-03:00",
                              "mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "source_freshness_renewed": False,
            "analysis_performed": False},
            "monthly": {"state": "COMPLETE", "revisions": {"2026-12": 1}},
            "paper_retrospective": {"state": "COMPLETE", "counts": {"positions": 0, "fills": 0}},
            "scalping": {"state": "OBSERVED", "counts": {}},
            "fci": {"state": "UNAVAILABLE", "native_assets": 0, "nav_histories": 0, "dated_terms_ready": 0,
                    "required_nav_ready": 0, "availability": "UNAVAILABLE"}}


def eod_details(sha):
    return {"schema": "rc6.iol.daily-eod.receipt.v1", "source": "IOL_REST", "source_sha": sha,
            "scope": "NATIVE_IOL_SYMBOL_MARKET_DAILY", "state": "NO_VERIFICADO", "coverage_state": "PARTIAL",
            "required_native_series": 0, "verified_native_series": 0, "paper_entry_authority": False,
            "density_authority": False, "all_families_approved": False}


FUND_MARKER = ("IOL_FUND_COLLECTION=UPDATED CALLS=36 OAUTH=0 STEPS=18 OBSERVED=18 UNAVAILABLE=0 "
               "NAV_VALUES=0 REMAINING=0 REASON=FCI_NATIVE_STEP_OBSERVED CHECKED_AT=2026-12-08T15:00:00+00:00\n")


def frozen_scheduler_time(iso):
    stamp = datetime.fromisoformat(iso)
    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp.astimezone(tz) if tz is not None else stamp.replace(tzinfo=None)
    return patch.object(jobs, "datetime", FrozenClock)


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.identity = host.Identity(os.getuid(), os.getgid(), "porotaadmin", self.root / "home")
        host.private_dir(self.identity.state)
        with host.user_lock(self.identity.state / "deploy.lock"), \
                host.user_lock(self.identity.state / host.DEPLOY_ADMISSION_LOCK):
            pass
        self.current = {"source_sha": "a" * 40, "source_tree": "e" * 40, "image_id": "sha256:" + "c" * 64,
                        "roles": {"observer": "1" * 64, "dashboard": "2" * 64}}
        self.calls = []
        def command_result(*args, timeout):
            self.calls.append(args)
            return subprocess.CompletedProcess(args, 0, stdout="")
        self.manager = types.SimpleNamespace(
            docker=types.SimpleNamespace(call=lambda *args, **kwargs: self.calls.append(args), command_result=command_result),
            check_role=lambda current, role: {"State": {"Running": True}})

    def test_private_phase_gate_rejects_stale_or_direct_invocations_without_docker(self):
        candle = "porota-candle-integrity-rc6.service"
        full = "porota-full-db-integrity-rc6.service"
        cases = [
            (candle, "2026-12-25T12:00:00-03:00", "NON_TRADING_DAY", 0),
            (full, "2026-12-30T12:00:00-03:00", "OUTSIDE_DB_POSTCLOSE", 0),
            (full, "2026-12-30T23:45:00-03:00", "OUTSIDE_DB_POSTCLOSE", 0),
            (jobs.INMARKET, "2026-12-30T10:29:59-03:00", "OUTSIDE_COLLECTOR_WINDOW", 0),
            (jobs.INMARKET, "2026-12-30T17:00:00-03:00", "OUTSIDE_COLLECTOR_WINDOW", 0),
            *((unit, "2027-01-05T12:00:00-03:00", "CALENDAR_YEAR_UNVERIFIED", 2)
              for unit in (candle, full, jobs.INMARKET)),
        ]
        for unit, stamp, reason, code in cases:
            with self.subTest(unit=unit, stamp=stamp), frozen_scheduler_time(stamp), \
                    patch.object(jobs, "read_release_state", return_value=(self.current, {})), \
                    patch.object(jobs, "verified_host", side_effect=AssertionError("not due: no Docker")):
                result = jobs.run_job(unit, root=self.root, identity=self.identity)
                self.assertEqual(result["reason"], reason)
                self.assertEqual(result["source_sha"], self.current["source_sha"])
                self.assertEqual(result["image_id"], self.current["image_id"])
                self.assertEqual(result["exit_code"], code)
                self.assertEqual(result["state"], "BLOQUEADO" if code else "NOT_DUE")
                self.assertEqual(result["commands"], [])
                self.assertEqual(self.calls, [])

    def test_private_phase_gate_exact_known_boundaries_and_other_owners_untouched(self):
        candle = "porota-candle-integrity-rc6.service"
        full = "porota-full-db-integrity-rc6.service"
        for unit, stamp in ((candle, "2026-12-30T23:45:00-03:00"),
                            (full, "2026-12-30T23:20:00-03:00"),
                            (jobs.INMARKET, "2026-12-30T10:30:00-03:00"),
                            (jobs.INMARKET, "2026-12-30T16:59:59-03:00")):
            self.assertIsNone(jobs.scheduled_phase_denial(unit, datetime.fromisoformat(stamp)))
        unknown = datetime.fromisoformat("2027-01-05T12:00:00-03:00")
        for unit in (jobs.PREOPEN, jobs.INTROSPECTION, jobs.PUBLISH, jobs.POSTCLOSE,
                     jobs.IOL_COLLECTOR, jobs.IOL_HEALTH):
            self.assertIsNone(jobs.scheduled_phase_denial(unit, unknown))
        result = jobs.scheduled_phase_denial(candle, datetime(2026, 12, 30))
        self.assertEqual(result["reason"], "CLOCK_MISSING_TIMEZONE")
        self.assertEqual(result["exit_code"], 2)

    def test_exact_pair_allows_scheduled_paper_work_and_rejects_extra_roles(self):
        self.current.update(daemon_id="fixture")
        self.manager.boundary = lambda: "fixture"
        self.manager.check_role = lambda current, role: {"State": {"Running": True}}
        with patch.object(jobs, "read_release_state", return_value=(self.current, {})), \
             patch.object(jobs, "Host", return_value=self.manager), \
             patch.object(jobs, "database_snapshot", return_value={"real_orders_sent": 0}):
            self.assertEqual(jobs.verified_host(self.root, self.identity)[1], self.current)
            self.current["roles"]["unexpected"] = "3" * 64
            with self.assertRaisesRegex(host.Hold, "SCHEDULER_PAIR_REQUIRED"):
                jobs.verified_host(self.root, self.identity)

    def test_postclose_preserves_three_independent_commands_only(self):
        self.current.update(deployment_sha="d" * 40, source_tree="e" * 40,
                            health={"orders_guard": "BLOCKED"})
        def command_result(*args, timeout):
            self.calls.append(args)
            self.assertGreater(timeout, 0)
            return subprocess.CompletedProcess(args, 0, stdout="")

        self.manager.docker.command_result = command_result
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "postclose_deadline", return_value=jobs.monotonic()+100), \
             patch.object(jobs, "database_snapshot", return_value={"real_orders_sent": 0}):
            result = jobs.run_job(jobs.POSTCLOSE, root=self.root, identity=self.identity)
        self.assertEqual([command[9] for command in self.calls[:3]], ["/app/rc6_snapshot.py",
            "/app/rc6_postclose_review.py", "/app/rc6_decision_evidence_report.py"])
        self.assertTrue(all(command[:3] == ("container", "exec", "2" * 64) for command in self.calls))
        self.assertTrue(all(command[3:7] == ("python","-B","-c",jobs.POSTCLOSE_CHILD_BUDGET) for command in self.calls))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(result["commands"][-1]["result"], "EXIT_ZERO")
        self.assertEqual(result["state"], "EXECUTED")

    def test_preopen_uses_current_source_explicit_rootless_environment_and_shared_lock(self):
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)
        def run(command, **kwargs):
            self.assertEqual(command, ("/usr/bin/python3", "-B", str(source / "rc6_preopen.py"), "--publish-paper-gate"))
            self.assertEqual(kwargs["env"]["POROTA_RUNTIME_BACKEND"], "ROOTLESS")
            self.assertEqual(kwargs["env"]["PYTHONPATH"], str(source))
            self.assertEqual(kwargs["env"]["DOCKER_HOST"], f"unix://{self.identity.socket}")
            with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                with host.user_lock(self.identity.state / "deploy.lock"):
                    pass
            return subprocess.CompletedProcess(command, 0)
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={}):
            jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity, run=run)

    def test_post_deploy_preopen_uses_exact_release_and_preserves_typed_go_receipt(self):
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)
        self.current["database"] = {"real_orders_sent": 0}

        def run(command, **kwargs):
            self.assertEqual(command, ("/usr/bin/python3", "-B", str(source / "rc6_preopen.py"),
                                       "--revalidate-release", self.current["source_sha"]))
            kwargs["stdout"].write(json.dumps({
                "schema": "POROTA_RC6_PREOPEN_V3", "status": "GREEN",
                "paper_admission_receipt": {"status": "GO_PAPER_SCALPING",
                                            "reason": "PAPER_CURRENT_RELEASE_REVALIDATED"},
                "raw": "PRIVATE_PAYLOAD",
            }).encode())
            return subprocess.CompletedProcess(command, 0)

        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value=self.current["database"]):
            result = jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity, run=run,
                                  revalidate_paper_gate=True)
        self.assertEqual(result["source_sha"], self.current["source_sha"])
        self.assertEqual(result["commands"][0]["result"], "GO_PAPER_SCALPING")
        self.assertEqual(result["commands"][0]["source_tree"], self.current["source_tree"])
        self.assertNotIn("PRIVATE_PAYLOAD", json.dumps(result))

    def test_iol_jobs_use_the_verified_observer_namespace_and_preserve_typed_receipt(self):
        self.current["database"] = {"real_orders_sent": 0}
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)

        def exec_observer(*args, timeout):
            self.calls.append(args)
            self.assertEqual(args[-6:], ("1" * 64, "python", "-B", "-m",
                                        "scripts.rc6_iol_observation_collect", "--oauth-health"))
            self.assertIn("POROTA_IOL_OPERATIONAL_DB=/app/data/paper_v17/observer_v17.db", args)
            self.assertNotIn("2" * 64, args)
            return subprocess.CompletedProcess(args, 0, stdout='{"result":"AUTHENTICATED"}')

        def exec_collector(*args, timeout):
            self.assertEqual(args[-5:], ("1" * 64, "python", "-B", "-m", "scripts.rc6_iol_observation_collect"))
            self.assertIn("POROTA_IOL_OBSERVATION_SCOPE=AUDIT_ALL", args)
            return subprocess.CompletedProcess(args, 0, stdout="IOL_OBSERVATION_COLLECTION=COMPLETE READY=1")

        def source_cycle(**kwargs):
            self.assertEqual(kwargs["release_database"], self.current["database"])
            self.assertTrue(kwargs["iol_runner"](timeout=110).stdout.startswith("IOL_OBSERVATION_COLLECTION=COMPLETE"))
            return {"status": "COMPLETE", "stages": {"iol": "OK"}}

        self.manager.docker.command_result = exec_observer
        with patch.object(jobs, "database_snapshot", return_value=self.current["database"]):
            health = jobs.run_iol_job(jobs.IOL_HEALTH, self.root, self.identity, self.current,
                                      manager=self.manager)
            self.assertEqual(health, {"source": "IOL_REST", "result": "AUTHENTICATED", "exit_code": 0})
            self.manager.docker.command_result = exec_collector
            with patch("scripts.rc6_source_cycle_dispatch.run_cycle", side_effect=source_cycle):
                collector = jobs.run_iol_job(jobs.IOL_COLLECTOR, self.root, self.identity, self.current,
                                             manager=self.manager)
            self.assertEqual(collector["exit_code"], 0)

    @frozen_scheduler_time("2026-12-28T14:10:00+00:00")
    def test_existing_iol_health_revalidates_only_when_technical_retry_is_due(self):
        self.current.update(market_provider="IOL_REST", database={"real_orders_sent": 0})
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)

        def live_preopen(command, **kwargs):
            self.assertEqual(command[-2:], ("--revalidate-release", self.current["source_sha"]))
            self.assertEqual(kwargs["env"]["POROTA_RC6_MARKET_PROVIDER"], "IOL_REST")
            self.assertLess(kwargs["timeout"], 60)
            with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                with host.user_lock(self.identity.state / "paper-preopen-revalidation.lock"):
                    pass
            kwargs["stdout"].write(json.dumps({
                "schema": "POROTA_RC6_PREOPEN_V3", "status": "GREEN",
                "paper_admission_receipt": {"status": "GO_PAPER_SCALPING",
                                            "reason": "PAPER_INTRADAY_PREOPEN_RECOVERED"},
            }).encode())
            return subprocess.CompletedProcess(command, 0)

        health = {"source": "IOL_REST", "result": "AUTHENTICATED", "exit_code": 0}
        delayed_health = {"source": "IOL_REST", "result": "IOL_GATEWAY_HEALTH_TIMEOUT", "exit_code": 2}
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value=self.current["database"]), \
             patch.object(jobs, "run_iol_job", side_effect=[delayed_health, health, health]), \
             patch.object(jobs, "iol_recovery_due", side_effect=[True, False]) as retry:
            live = jobs.run_job(jobs.IOL_HEALTH, root=self.root, identity=self.identity, run=live_preopen)
            self.assertEqual(live["paper_recovery"]["result"], "GO_PAPER_SCALPING")
            self.assertEqual(live["commands"], [delayed_health])
            self.assertEqual(live["exit_code"], 2)
            repeated = jobs.run_job(jobs.IOL_HEALTH, root=self.root, identity=self.identity, run=live_preopen)
            self.assertNotIn("paper_recovery", repeated)
            reference = jobs.run_job(jobs.IOL_HEALTH, root=self.root, identity=self.identity, run=live_preopen,
                                     verify_rest=True)
            self.assertNotIn("paper_recovery", reference)
            self.assertEqual(retry.call_count, 2)

    def test_iol_health_reference_window_is_independent_and_manual_probe_never_renews(self):
        from scripts.rc6_reference_renewal import SCHEMA

        self.current.update(market_provider="IOL_REST", database={"real_orders_sent": 0})
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)
        health = {"source": "IOL_REST", "result": "IOL_GATEWAY_HEALTH_TIMEOUT", "exit_code": 2}
        reference = {"schema": SCHEMA, "status": "UNCHANGED", "source": "CAFCI",
                     "target": "2026-12-28", "sha256": "a" * 64,
                     "reference_only": True, "entry_authority": False, "real_orders_sent": 0}
        calls = []

        def run_reference(command, **kwargs):
            calls.append(command)
            self.assertEqual(command[:4], ("/usr/bin/python3", "-B", "-m", "scripts.rc6_reference_renewal"))
            self.assertEqual(command[-2], "--at")
            self.assertEqual(kwargs["cwd"], source)
            self.assertEqual(kwargs["timeout"], 6)
            self.assertEqual(set(kwargs["env"]), {"PATH", "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "LANG"})
            return subprocess.CompletedProcess(command, 0, stdout="RC6_REFERENCE_RENEWAL=" + json.dumps(reference))

        for stamp, manual, due in (("2026-12-28T12:29:59+00:00", False, False),
                                   ("2026-12-28T12:30:00+00:00", False, True),
                                   ("2026-12-28T13:29:59+00:00", False, True),
                                   ("2026-12-28T13:30:00+00:00", False, False),
                                   ("2026-12-28T12:45:00+00:00", True, False)):
            with self.subTest(stamp=stamp, manual=manual), frozen_scheduler_time(stamp), \
                 patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
                 patch.object(jobs, "database_snapshot", return_value=self.current["database"]), \
                 patch.object(jobs, "run_iol_job", return_value=health) as probe, \
                 patch.object(jobs, "run_paper_revalidation", return_value=None), \
                 patch.object(jobs, "refresh_pending_fund_nav", return_value=None):
                before = len(calls)
                result = jobs.run_job(jobs.IOL_HEALTH, root=self.root, identity=self.identity,
                                      verify_rest=manual, run=run_reference)
                self.assertEqual(result["commands"], [health])
                self.assertEqual(result["exit_code"], 2)
                self.assertEqual(probe.call_count, 1)
                self.assertEqual(len(calls) - before, int(due))
                self.assertEqual(result.get("public_reference_renewal"), reference if due else None)

    def test_release_refresh_uses_installed_producers_and_rechecks_native_database(self):
        from scripts import rc6_source_cycle_dispatch as dispatch

        self.current.update(market_provider="IOL_REST", attempt="9-1", database={"real_orders_sent": 0})
        details = release_details(self.current["source_sha"])
        commands = []
        # Execute the regular dispatcher before its release consumer. Only
        # provider subprocesses and the independent DB seal are fixtures;
        # both entry points must create/acquire the actual shared inode.
        path = self.identity.state / "iol-source-cycle.lock"
        market = self.root / "market"
        market.mkdir()
        outputs = {Path(relative).name: output for _, relative, _, output in dispatch.STAGES}

        def capture(command, **_kwargs):
            with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                with host.user_lock(path):
                    self.fail("strict consumer entered during regular capture")
            output = market / outputs[Path(command[1]).name]
            output.write_text('{"capture_fixture":true}')
            if Path(command[1]).name == "rc6_iol_observation_collect.py":
                (market / "iol_family_reference_latest.json").write_text('{"capture_fixture":true}')
            return subprocess.CompletedProcess(command, 0, "IOL_OBSERVATION_COLLECTION=COMPLETE QUOTE_REFERENCE=UPDATED FAMILY_REFERENCE=UPDATED READY=1 OBSERVED=1\n")

        with patch.object(host, "database_snapshot", return_value=self.current["database"]):
            produced = dispatch.run_cycle(now=datetime(2026, 12, 4, 14, 0, tzinfo=dispatch.ART),
                db=self.root / "native.db", market_root=market, lock=path,
                release_database=self.current["database"], runner=capture)
        self.assertEqual(produced["status"], "COMPLETE")
        inode = path.stat().st_ino

        def call(*args, **kwargs):
            commands.append(args)
            if "--funds-only" in args:
                with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                    with host.user_lock(self.identity.state / "iol-source-cycle.lock"):
                        pass
                return subprocess.CompletedProcess(args, 0, FUND_MARKER)
            if "/app/rc6_iol_daily_eod.py" in args:
                self.assertEqual(kwargs["timeout"], 30)
                return subprocess.CompletedProcess(args, 0, json.dumps(eod_details(self.current["source_sha"])))
            return subprocess.CompletedProcess(args, 0, json.dumps(details))

        self.manager.docker.command_result = call
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value=self.current["database"]) as identity:
            result = jobs.run_release_evidence(root=self.root, identity=self.identity)
        self.assertEqual(identity.call_count, 3)
        self.assertEqual(path.stat().st_ino, inode)
        self.assertEqual(path.stat().st_mode & 0o7777, 0o600)
        self.assertEqual(result["commands"][0]["details"], {**details, "native_eod": eod_details(self.current["source_sha"])})
        self.assertEqual(result["commands"][0]["fund_collection"], "UPDATED")
        self.assertEqual(result["source_sha"], self.current["source_sha"])
        self.assertTrue(any("--funds-only" in cmd and "--max-fund-steps" in cmd for cmd in commands))
        self.assertTrue(any("scripts.rc6_learning_release_refresh" in cmd for cmd in commands))
        self.assertLess(next(i for i,c in enumerate(commands) if "/app/rc6_iol_daily_eod.py" in c),
                        next(i for i,c in enumerate(commands) if "scripts.rc6_learning_release_refresh" in c))
        self.assertFalse(any("validation_projection" in cmd for cmd in self.calls))

    def test_release_refresh_preserves_typed_source_lock_failures_without_child_work(self):
        from scripts.rc6_source_cycle_dispatch import SourceCycleBlocked

        self.current.update(market_provider="IOL_REST", database={"real_orders_sent": 0})
        for source, normalized in (("SOURCE_CYCLE_LOCK_BUSY", "OWNER_BUSY"),
                                   ("SOURCE_CYCLE_LOCK_UNSAFE", "LOCK_UNSAFE")):
            with self.subTest(source=source), \
                 patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
                 patch.object(jobs, "database_snapshot", return_value=self.current["database"]), \
                 patch("scripts.rc6_source_cycle_dispatch.source_cycle_lock", side_effect=SourceCycleBlocked(source)), \
                 self.assertRaisesRegex(host.Hold, "^" + normalized + "$"):
                jobs.run_release_evidence(root=self.root, identity=self.identity)
        self.assertEqual(self.calls, [])

    def test_release_refresh_cannot_report_a_partial_publication_as_complete(self):
        self.current.update(market_provider="IOL_REST", attempt="9-1", database={"real_orders_sent": 0})

        def call(*args, **kwargs):
            if "--funds-only" in args:
                return subprocess.CompletedProcess(args, 0, FUND_MARKER)
            if "/app/rc6_iol_daily_eod.py" in args:
                return subprocess.CompletedProcess(args, 0, json.dumps(eod_details(self.current["source_sha"])))
            return subprocess.CompletedProcess(args, 2, json.dumps({"source": "RC6_RELEASE_EVIDENCE",
                "result": "REFRESH_PARTIAL", "real_orders_sent": 0}))

        self.manager.docker.command_result = call
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value=self.current["database"]), \
             self.assertRaisesRegex(host.Hold, "LEARNING_RELEASE_REFRESH_INCOMPLETE"):
            jobs.run_release_evidence(root=self.root, identity=self.identity)
        self.assertEqual(sum("validation_projection" in cmd for cmd in self.calls), 0)

    def test_release_evidence_preserves_intraday_deferred_scope_and_zero_source_availability(self):
        details = release_details(self.current["source_sha"])
        details["state"] = "PARTIAL_SCOPE"
        details["monthly"] = {"state": "DEFERRED_ACTIVE_SESSION", "reason": "RUNTIME_SESSION_NOT_CLOSED"}
        self.assertTrue(jobs.learning_release_receipt_valid(details, self.current["source_sha"]))
        self.assertEqual(details["fci"]["availability"], "UNAVAILABLE")
        details["release_sha"] = "f" * 40
        self.assertFalse(jobs.learning_release_receipt_valid(details, self.current["source_sha"]))
        eod = eod_details(self.current["source_sha"])
        self.assertEqual(jobs.native_eod_receipt(json.dumps(eod), self.current["source_sha"])["coverage_state"], "PARTIAL")
        eod["coverage_state"] = "COMPLETE"
        with self.assertRaisesRegex(host.Hold, "NATIVE_EOD_RELEASE_RECEIPT_UNVERIFIED"):
            jobs.native_eod_receipt(json.dumps(eod), self.current["source_sha"])

    def test_release_counterfactual_requires_exact_deferral_without_fabricated_completion(self):
        from copy import deepcopy
        clean = release_details(self.current["source_sha"])
        self.assertTrue(jobs.learning_release_receipt_valid(clean, self.current["source_sha"]))
        for field, bad in (("state", "COMPLETE"), ("reason", "MARKET_CLOSED"),
                           ("calendar_phase_due", 0), ("calendar_phase_due", True),
                           ("calendar_phase_reason", "VERIFIED_PPT_CLOSE"),
                           ("latest_complete_session", "2026-12-08"),
                           ("canonical_window_start", None), ("mode", "LIVE"),
                           ("source_freshness_renewed", True), ("analysis_performed", True),
                           ("real_orders_sent", False), ("real_orders_sent", 1),
                           ("decisions", 0)):
            details = deepcopy(clean)
            details["counterfactual"][field] = bad
            self.assertFalse(jobs.learning_release_receipt_valid(details, self.current["source_sha"]), field)
        for field, bad in (("state", "COMPLETE"), ("session", "2026-12-08"),
                           ("known_at", None), ("real_orders_sent", False)):
            details = deepcopy(clean)
            details[field] = bad
            self.assertFalse(jobs.learning_release_receipt_valid(details, self.current["source_sha"]), field)

    def test_runtime_evidence_runs_the_verified_publisher_under_the_shared_lock(self):
        self.current["source_tree"] = "b" * 40
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)

        def run(command, **kwargs):
            self.assertEqual(command, ("/bin/sh", str(source / "scripts/porota_publish_runtime_evidence_github_rc6.sh"),
                                       "--verified-release"))
            self.assertEqual(kwargs["env"]["POROTA_BUILD_SHA"], self.current["source_sha"])
            self.assertEqual(kwargs["env"]["POROTA_CANDIDATE_TREE_SHA"], self.current["source_tree"])
            with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                with host.user_lock(self.identity.state / "deploy.lock"):
                    pass
            return subprocess.CompletedProcess(command, 0)

        with patch.object(jobs, "read_release_state", return_value=(self.current, {})), \
             patch.object(jobs, "byma_paper_spot_phase", return_value="OPEN"):
            jobs.publish_runtime_evidence(self.identity, root=self.root, run=run)

    def test_periodic_reports_skip_outside_the_wheel_without_docker_or_publishing(self):
        with patch.object(jobs, "read_release_state", return_value=(self.current, {})), \
             patch.object(jobs, "byma_paper_spot_phase", return_value="CLOSED"), \
             patch.object(jobs, "verified_host", side_effect=AssertionError("unexpected Docker read")):
            def run(*args, **kwargs):
                self.fail("scheduled report started outside the wheel")

            for unit in (jobs.INTROSPECTION, jobs.PUBLISH):
                receipt = jobs.run_job(unit, root=self.root, identity=self.identity, run=run)
                self.assertEqual(receipt["state"], "SKIPPED")
                self.assertEqual(receipt["exit_code"], 0)
                self.assertEqual(receipt["reason"], "REPORT_OUTSIDE_PAPER_WHEEL")
            receipt = jobs.publish_runtime_evidence(self.identity, root=self.root, run=run)
            self.assertEqual(receipt["unit"], "porota-runtime-evidence-rc6.service")
            self.assertEqual(receipt["state"], "SKIPPED")
            self.assertEqual(receipt["source_sha"], self.current["source_sha"])
            self.assertEqual(receipt["exit_code"], 0)

    def test_preopen_red_child_reports_only_allowlisted_checks_and_preserves_exit_two(self):
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)
        private = "PRIVATE_PREOPEN_TOKEN_NOT_FOR_JOURNAL"
        def run(command, **kwargs):
            self.assertNotEqual(kwargs["stdout"], subprocess.DEVNULL)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            body = {"schema": "POROTA_RC6_PREOPEN_V3", "status": "RED",
                    "red_checks": ["observer_db", "byma_morning_watch"],
                    "checks": {
                        "observer_db": {"state": "RED", "reason": private},
                        "byma_morning_watch": {"state": "RED",
                                               "reason": "BYMA_WATCH_DEGRADED",
                                               "errors": [private]},
                    }}
            kwargs["stdout"].write(json.dumps(body).encode("utf-8"))
            return subprocess.CompletedProcess(command, 2)
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={"real_orders_sent": 0}):
            result = jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity, run=run)
        self.assertEqual(result["state"], "BLOQUEADO")
        self.assertEqual(result["failure_signature"], "PREOPEN_RED_CHECKS")
        self.assertEqual(result["preopen_red_checks"], ["observer_db", "byma_morning_watch"])
        self.assertEqual(result["preopen_red_reasons"], {"byma_morning_watch": "BYMA_WATCH_DEGRADED"})
        self.assertEqual(result["child_exit_code"], 2)
        self.assertEqual(result["exit_code"], 2)
        self.assertNotIn(private, json.dumps(result))

    def test_preopen_ignores_unverified_byma_subreason_but_records_red_check(self):
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)
        private = "BYMA_WATCH_PRIVATE_ERROR_NOT_FOR_JOURNAL"
        for details in ({"state": "RED", "reason": private},
                        {"state": "RED", "reason": [private]},
                        {"state": "GREEN", "reason": "BYMA_WATCH_DEGRADED"}):
            with self.subTest(details=details):
                def run(command, **kwargs):
                    body = {"schema": "POROTA_RC6_PREOPEN_V3", "status": "RED",
                            "red_checks": ["byma_morning_watch"],
                            "checks": {"byma_morning_watch": details}}
                    kwargs["stdout"].write(json.dumps(body).encode("utf-8"))
                    return subprocess.CompletedProcess(command, 2)
                with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
                     patch.object(jobs, "database_snapshot", return_value={}):
                    result = jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity, run=run)
                self.assertEqual(result["failure_signature"], "PREOPEN_RED_CHECKS")
                self.assertEqual(result["preopen_red_checks"], ["byma_morning_watch"])
                self.assertNotIn("preopen_red_reasons", result)
                self.assertNotIn(private, json.dumps(result))

    def test_intraday_receipt_preserves_typed_red_checks_and_both_clocks(self):
        value = {"schema": "POROTA_RC6_PREOPEN_V3", "status": "RED",
                 "generated_at_ar": "2026-11-30T16:56:00-03:00",
                 "red_checks": ["byma_morning_watch"],
                 "checks": {"byma_morning_watch": {"state": "RED", "reason": "BYMA_WATCH_NOT_TODAY",
                                                  "errors": ["PRIVATE_PROVIDER_DETAIL"]}},
                 "paper_admission_receipt": {
                     "status": "NO_GO_PAPER_SCALPING", "reason": "PAPER_INTRADAY_REVALIDATION_PROBE_FAILED",
                     "t10_state": "T10_OTHER_RELEASE"}}
        output = io.BytesIO()
        output.write(json.dumps(value).encode())
        result = jobs.read_release_revalidation(output, 2)
        self.assertEqual(result["preopen_red_checks"], ["byma_morning_watch"])
        self.assertEqual(result["preopen_red_reasons"], {"byma_morning_watch": "BYMA_WATCH_NOT_TODAY"})
        self.assertEqual(result["checked_at_ar"], "2026-11-30T16:56:00-03:00")
        self.assertEqual(result["checked_at_utc"], "2026-11-30T19:56:00+00:00")
        self.assertEqual(result["t10_state"], "T10_OTHER_RELEASE")
        self.assertNotIn("PRIVATE_PROVIDER_DETAIL", json.dumps(result))

    def test_preopen_rejects_a_future_byma_receipt_dated_today(self):
        at = datetime(2026, 11, 24, 10, 20, tzinfo=preopen.TZ)

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz):
                return at.astimezone(tz)

        latest = self.root / "byma_morning_watch_latest.json"
        latest.write_text(json.dumps({"state": "NO_CHANGE",
                                      "observed_at": "2026-11-24T14:00:00Z"}), encoding="utf-8")
        with patch.object(preopen, "datetime", FixedDateTime), \
             patch.object(preopen, "BYMA_MORNING_WATCH", latest):
            result = preopen.byma_morning_watch(at.date())
        self.assertEqual(result["state"], "RED")
        self.assertEqual(result["reason"], "BYMA_WATCH_TIMESTAMP_FUTURE")

    def test_preopen_untrusted_child_receipt_never_publishes_raw_values(self):
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)
        private = "PRIVATE_PREOPEN_TRACE_NOT_FOR_JOURNAL"
        def run(command, **kwargs):
            body = {"schema": "POROTA_RC6_PREOPEN_V3", "status": "RED",
                    "red_checks": [private], "checks": {"private": private}}
            kwargs["stdout"].write(json.dumps(body).encode("utf-8"))
            return subprocess.CompletedProcess(command, 2)
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={"real_orders_sent": 0}):
            result = jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity, run=run)
        self.assertEqual(result["failure_signature"], "PREOPEN_CHILD_RECEIPT_UNVERIFIED")
        self.assertEqual(result["preopen_red_checks"], [])
        self.assertEqual(result["exit_code"], 2)
        self.assertNotIn(private, json.dumps(result))

    def test_preopen_child_exception_exit_is_not_generic_79(self):
        source = self.identity.state / "releases" / self.current["source_sha"] / "source"
        host.private_dir(source)
        def run(command, **kwargs):
            kwargs["stdout"].write(b"private traceback")
            return subprocess.CompletedProcess(command, 1)
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={"real_orders_sent": 0}):
            result = jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity, run=run)
        self.assertEqual(result["failure_signature"], "PREOPEN_CHILD_EXIT_1")
        self.assertEqual(result["exit_code"], 1)
        self.assertNotIn("private traceback", json.dumps(result))

    def test_preopen_dispatcher_hold_keeps_cause_but_not_generic_79(self):
        stream = io.StringIO()
        with patch.object(jobs.Identity, "current", return_value=self.identity), \
             patch.object(jobs, "run_job", side_effect=host.Hold("PAPER_ZERO_REQUIRED")), \
             redirect_stdout(stream):
            code = jobs.main(["--unit", jobs.PREOPEN])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stream.getvalue())["failure_signature"], "PAPER_ZERO_REQUIRED")

    def test_nonpreopen_dispatcher_hold_keeps_cause_without_generic_79(self):
        stream = io.StringIO()
        with patch.object(jobs.Identity, "current", return_value=self.identity), \
             patch.object(jobs, "run_job", side_effect=host.Hold("SCHEDULER_SOURCE_CUSTODY")), \
             redirect_stdout(stream):
            code = jobs.main(["--unit", "porota-candle-integrity-rc6.service"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stream.getvalue())["failure_signature"], "SCHEDULER_SOURCE_CUSTODY")

    def test_collector_journals_docker_timeout_and_unavailable_without_command_data(self):
        for failure, reason in ((subprocess.TimeoutExpired("private argv", 15), "TIMEOUT"),
                                (FileNotFoundError("private socket"), "UNAVAILABLE")):
            with self.subTest(reason=reason):
                def failing_command(*args, **kwargs):
                    raise failure
                def verify(*args):
                    host.Docker(self.identity, run=failing_command).call("container", "inspect", "private container")
                stream = io.StringIO()
                with patch.object(jobs.Identity, "current", return_value=self.identity), \
                     patch.object(jobs, "verified_host", side_effect=verify), redirect_stdout(stream):
                    code = jobs.main(["--unit", jobs.IOL_COLLECTOR])
                receipt = json.loads(stream.getvalue())
                self.assertEqual((code, receipt["state"], receipt["failure_signature"]),
                                 (1, "BLOQUEADO", "DOCKER_COMMAND_UNAVAILABLE"))
                self.assertEqual(receipt["docker_failure"], {"operation": "CONTAINER_INSPECT", "result": reason,
                                                             "returncode": None})
                self.assertNotIn("private", stream.getvalue())

    def test_deploy_lock_prevents_any_job_or_docker_call(self):
        with host.user_lock(self.identity.state / "deploy.lock"), \
             patch.object(jobs, "verified_host") as verified, \
             self.assertRaisesRegex(host.Hold, "DEPLOY_IN_PROGRESS"):
            jobs.run_job(jobs.PREOPEN, root=self.root, identity=self.identity)
        verified.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_private_publisher_bridge_cannot_forward_arbitrary_docker_commands(self):
        valid = ["exec", "porota_production_observer", "python", "/app/ops_publish_introspection_rc6.py",
                 "--output-dir", "/app/data/introspection_publish", "--record-status", "PUBLISHED",
                 "--day", "2026-11-15", "--retention-days", "90"]
        self.assertEqual(jobs.publisher_command(valid), tuple(valid[2:]))
        for bad in (["rm", "foreign"], valid[:1] + ["foreign"] + valid[2:],
                    valid + ["--output-dir", "/app/data/other"], valid + ["--token", "private"]):
            with self.subTest(arguments=bad), self.assertRaisesRegex(host.Hold, "SCHEDULER_DOCKER_BRIDGE_SCOPE"):
                jobs.publisher_command(bad)

    @frozen_scheduler_time("2026-12-30T15:00:00+00:00")
    def test_only_introspection_preserves_its_classified_critical_exit_two(self):
        def run(command, **kwargs):
            self.calls.append((command, kwargs["timeout"]))
            return subprocess.CompletedProcess(command, 2, "private report content", "")
        self.manager.docker = host.Docker(self.identity, run=run)
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={}), \
             patch.object(jobs, "byma_paper_spot_phase", return_value="OPEN"):
            result = jobs.run_job(jobs.INTROSPECTION, root=self.root, identity=self.identity)
            self.assertEqual(result["exit_code"], 2)
            self.assertNotIn("private report", json.dumps(result))
            with self.assertRaisesRegex(host.Hold, "DOCKER_COMMAND_FAILED"):
                jobs.run_job("porota-candle-integrity-rc6.service", root=self.root, identity=self.identity)

    @frozen_scheduler_time("2026-12-30T23:21:00-03:00")
    def test_full_integrity_preserves_its_existing_fifteen_minute_limit(self):
        def call(*command, **kwargs):
            self.assertEqual(kwargs["timeout"], 900)
        self.manager.docker.call = call
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={}):
            jobs.run_job("porota-full-db-integrity-rc6.service", root=self.root, identity=self.identity)

    @frozen_scheduler_time("2026-12-30T15:00:00+00:00")
    def test_inmarket_uses_the_sample_source_of_the_verified_release(self):
        (self.identity.state / "inmarket-baseline-20260917").write_text("42\n")
        with patch.object(jobs, "verified_host", return_value=(
                self.manager, self.current | {"market_provider": "IOL_REST"}, {})), \
             patch.object(jobs, "database_snapshot", return_value={}):
            receipt = jobs.run_job(jobs.INMARKET, root=self.root, identity=self.identity)
            self.assertEqual(receipt["exit_code"], 0)
            self.assertEqual(self.calls, [("container", "exec", self.current["roles"]["observer"],
                "python", "/app/scripts/rc6_candle_inmarket_evidence.py",
                "--sample-source", "IOL_REST_TRADE_SAMPLE", "--summary-path",
                "/app/data/validation/candle_inmarket_latest.json", "--journal-receipt")])
        for profile in ({"market_provider": "PPI"}, {}):
            self.calls.clear()
            with self.subTest(profile=profile), \
                 patch.object(jobs, "verified_host", return_value=(self.manager, self.current | profile, {})), \
                 patch.object(jobs, "database_snapshot", return_value={}), \
                 patch.object(jobs, "read_regular", side_effect=AssertionError("unexpected legacy baseline")):
                with self.assertRaisesRegex(host.Hold, "INMARKET_MARKET_PROVIDER_UNVERIFIED"):
                    jobs.run_job(jobs.INMARKET, root=self.root, identity=self.identity)
                self.assertEqual(self.calls, [])

    @frozen_scheduler_time("2026-12-30T15:00:00+00:00")
    def test_inmarket_iol_does_not_need_a_legacy_baseline_file(self):
        self.current["market_provider"] = "IOL_REST"
        with patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={}), \
             patch.object(jobs, "read_regular", side_effect=AssertionError("unexpected cursor read")):
            self.assertEqual(jobs.run_job(jobs.INMARKET, root=self.root, identity=self.identity)["exit_code"], 0)

    @frozen_scheduler_time("2026-12-30T15:00:00+00:00")
    def test_inmarket_journals_separate_red_and_green_checks_when_latest_file_is_replaced(self):
        self.current["market_provider"] = "IOL_REST"
        latest = self.root / "private-summary.json"
        times = [f"2026-12-04T19:5{i}:00+00:00" for i in range(3)]
        data = {"current_cursor": 10, "worker_state": "RUNNING", "heartbeat_at": times[0],
                "quick_check": candles.DELEGATED_CHECK, "table_quick_checks": {k: "ok" for k in candles.REQUIRED_CANDLE_TABLES},
                "dirty_due_bars": 0, "dirty_open_bars": 2, "invalid_dirty_timestamp_count": 0,
                "sample_source": candles.IOL_SAMPLE_SOURCE, "iol_sampled_progress": {"identity": "private symbol"}}
        observations = [dict(data, worker_state="BACKLOG", dirty_due_bars=3), dict(data, iol_sampled_progress={}), data]
        invocations = iter(times)

        def child(*command, timeout):
            argv = list(command[4:]) + ["--observed-at", next(invocations)]
            argv[argv.index("--summary-path") + 1] = str(latest)
            stdout = io.StringIO()
            with patch.object(sys, "argv", argv), redirect_stdout(stdout):
                code = candles.main()
            return subprocess.CompletedProcess(command, code, stdout=stdout.getvalue())

        self.manager.docker.command_result = child
        journal = []
        with patch.object(jobs.Identity, "current", return_value=self.identity), \
             patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
             patch.object(jobs, "database_snapshot", return_value={}), \
             patch.object(candles, "collect_inputs", side_effect=observations):
            for expected in (1, 1, 0):
                stream = io.StringIO()
                with redirect_stdout(stream):
                    self.assertEqual(jobs.main(["--unit", jobs.INMARKET]), expected)
                self.assertNotIn("private", stream.getvalue())
                journal.append(json.loads(stream.getvalue()))

        self.assertEqual([row["state"] for row in journal], ["BLOQUEADO", "BLOQUEADO", "EXECUTED"])
        self.assertEqual([row["candle_evidence"]["observed_at"] for row in journal], times)
        self.assertEqual([{k for k, passed in row["candle_evidence"]["checks"].items() if not passed} for row in journal],
                         [{"candle_worker_running", "dirty_due_bars_zero"}, {"iol_receipts_both_resolutions"}, set()])
        self.assertEqual(journal[0]["candle_evidence"]["dirty_due_bars"], 3)
        self.assertEqual(journal[0]["docker_failure"], {"operation": "CONTAINER_EXEC", "result": "EXIT_NONZERO", "returncode": 1})
        self.assertEqual(json.loads(latest.read_text())["status"], "GREEN")

        for exit_code, output in ((0, "private stdout"), (1, json.dumps(journal[2]["candle_evidence"])),
                                  (125, "private daemon error"), (1, "[" * 1100 + "]" * 1100)):
            with self.subTest(exit_code=exit_code), \
                 patch.object(jobs, "verified_host", return_value=(self.manager, self.current, {})), \
                 patch.object(jobs, "database_snapshot", return_value={}), \
                 patch.object(self.manager.docker, "command_result", return_value=subprocess.CompletedProcess([], exit_code, output)):
                result = jobs.run_job(jobs.INMARKET, root=self.root, identity=self.identity)
                self.assertEqual(result["exit_code"], int(exit_code != 0))
                self.assertEqual(result["candle_evidence"]["status"], "NO_VERIFICADO")
                self.assertNotIn("checks", result["candle_evidence"])
                self.assertNotIn("private", json.dumps(result))

    def test_launcher_locks_before_loading_current_and_sanitizes_missing_receipt(self):
        account = types.SimpleNamespace(pw_uid=os.getuid(), pw_dir=str(self.identity.home))
        output = io.StringIO()
        namespace = {}
        with patch.object(setup.pwd, "getpwuid", return_value=account), redirect_stdout(output), \
             self.assertRaises(SystemExit) as stopped:
            exec(compile(jobs.LAUNCHER, "private-launcher", "exec"), namespace)
        self.assertEqual(stopped.exception.code, 1)
        failure = json.loads(output.getvalue())
        self.assertEqual(failure["failure_signature"], "SCHEDULER_LAUNCHER_CUSTODY")
        if os.getuid() == 0:
            # Native FCI replay uses namespace UID0 for its owner files. The
            # host launcher must reject that identity before opening a lock.
            # The same image's ordinary botuser suite exercises the positive
            # custody/mutex path below; neither path is skipped or stubbed.
            self.assertEqual(failure["failure_stage"], "IDENTITY")
            self.assertNotIn("lock", namespace)
            self.assertNotIn(str(self.root), output.getvalue())
            return
        self.assertEqual(failure["failure_stage"], "CURRENT_RELEASE")
        self.assertNotIn(str(self.root), output.getvalue())
        os.close(namespace["lock"])
        output = io.StringIO()
        namespace = {}
        with host.user_lock(self.identity.state / "deploy.lock"), \
             patch.object(setup.pwd, "getpwuid", return_value=account), redirect_stdout(output), \
             self.assertRaises(SystemExit) as stopped:
            exec(compile(jobs.LAUNCHER, "private-launcher", "exec"), namespace)
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(json.loads(output.getvalue())["state"], "SKIPPED")
        os.close(namespace["lock"])

    def test_read_only_hardening_allows_shared_launcher_locks(self):
        account = types.SimpleNamespace(pw_uid=os.getuid(), pw_dir=str(self.identity.home))
        opened = []
        actual_open = os.open
        def readonly_open(path, flags, *args, **kwargs):
            if Path(path).name in ("deploy.lock", host.DEPLOY_ADMISSION_LOCK):
                opened.append((Path(path).name, flags))
                if flags & (os.O_ACCMODE | os.O_CREAT):
                    raise OSError("read-only hardened namespace")
            return actual_open(path, flags, *args, **kwargs)
        output, namespace = io.StringIO(), {}
        with patch.object(setup.pwd, "getpwuid", return_value=account), \
                patch.object(os, "open", side_effect=readonly_open), \
                redirect_stdout(output), self.assertRaises(SystemExit) as stopped:
            exec(compile(jobs.LAUNCHER, "private-launcher", "exec"), namespace)
        self.assertEqual(stopped.exception.code, 1)
        failure = json.loads(output.getvalue())
        if os.getuid() == 0:
            self.assertEqual(failure["failure_stage"], "IDENTITY")
            self.assertEqual(opened, [])
            return
        self.assertEqual(failure["failure_stage"], "CURRENT_RELEASE")
        self.assertEqual([name for name, _ in opened],
                         [host.DEPLOY_ADMISSION_LOCK, "deploy.lock"])
        self.assertTrue(all((flags & os.O_ACCMODE) == os.O_RDONLY for _, flags in opened))
        os.close(namespace["lock"])

    def test_launcher_does_not_create_missing_admission(self):
        account = types.SimpleNamespace(pw_uid=os.getuid(), pw_dir=str(self.identity.home))
        path = self.identity.state / host.DEPLOY_ADMISSION_LOCK
        path.unlink()
        output = io.StringIO()
        with patch.object(setup.pwd, "getpwuid", return_value=account), redirect_stdout(output), \
                self.assertRaises(SystemExit) as stopped:
            exec(compile(jobs.LAUNCHER, "private-launcher", "exec"), {})
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(json.loads(output.getvalue())["failure_stage"],
                         "IDENTITY" if os.getuid() == 0 else "DEPLOY_LOCK")
        self.assertFalse(path.exists())

    def test_launcher_v2_admission_stops_before_current_and_import(self):
        account = types.SimpleNamespace(pw_uid=os.getuid(), pw_dir=str(self.identity.home))
        output, namespace = io.StringIO(), {}
        with host.user_lock(self.identity.state / host.DEPLOY_ADMISSION_LOCK), \
             patch.object(setup.pwd, "getpwuid", return_value=account), redirect_stdout(output), \
             self.assertRaises(SystemExit) as stopped:
            exec(compile(jobs.LAUNCHER, "private-launcher", "exec"), namespace)
        failure = json.loads(output.getvalue())
        if os.getuid() == 0:
            # Native replay deliberately runs as capability-denied namespace
            # UID0. Verify the real identity gate; do not skip or fake UID.
            # The exact image's ordinary botuser suite runs the positive path.
            self.assertEqual(stopped.exception.code, 1)
            self.assertEqual(failure["state"], "BLOQUEADO")
            self.assertEqual(failure["failure_signature"], "SCHEDULER_LAUNCHER_CUSTODY")
            self.assertEqual(failure["failure_stage"], "IDENTITY")
            self.assertNotIn("lock", namespace)
            self.assertNotIn("admission", namespace)
            return
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(failure["state"], "SKIPPED")
        self.assertEqual(failure["failure_signature"], "DEPLOY_IN_PROGRESS")
        os.close(namespace["lock"])


# Native v1 bootstrap bytes, preserved as a custody regression.
LEGACY_LAUNCHER_FIXTURE = r'''#!/usr/bin/python3
import fcntl,json,os,pathlib,pwd,re,stat,sys
stage='IDENTITY'
try:
    p=pwd.getpwuid(os.getuid()); assert p.pw_uid>0
    stage='STATE_CUSTODY'
    state=pathlib.Path(p.pw_dir)/'.local/state/porota-rc6'
    assert not any(x.is_symlink() for x in (state,*state.parents))
    meta=state.stat(); assert meta.st_uid==p.pw_uid and stat.S_ISDIR(meta.st_mode) and not meta.st_mode&0o077
    stage='DEPLOY_LOCK'
    lock=os.open(state/'deploy.lock',os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    meta=os.fstat(lock); assert stat.S_ISREG(meta.st_mode) and meta.st_uid==p.pw_uid and meta.st_nlink==1 and not meta.st_mode&0o077
    try: fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({'schema':'porota.rootless.job.v1','state':'SKIPPED','failure_signature':'DEPLOY_IN_PROGRESS'}))
        raise SystemExit(0)
    # Keep lock open through source selection, import, the job and postflight.
    stage='CURRENT_RELEASE'
    current=state/'current.json'
    fd=os.open(current,os.O_RDONLY|os.O_NOFOLLOW); meta=os.fstat(fd)
    assert stat.S_ISREG(meta.st_mode) and meta.st_uid==p.pw_uid and meta.st_nlink==1 and not meta.st_mode&0o077 and meta.st_size<131072
    raw=os.read(fd,131073); os.close(fd); data=json.loads(raw)
    sha=data.get('source_sha',''); assert re.fullmatch('[0-9a-f]{40}',sha)
    stage='SOURCE_CUSTODY'
    source=state/'releases'/sha/'source'
    for directory in (state/'releases',source.parent,source):
        assert not directory.is_symlink()
        meta=directory.stat(); assert stat.S_ISDIR(meta.st_mode) and meta.st_uid==p.pw_uid and not meta.st_mode&0o022
    sys.path.insert(0,str(source))
    stage='SOURCE_IMPORT'
    from scripts.porota_rootless_jobs import main
except Exception:
    print(json.dumps({'schema':'porota.rootless.job.v1','state':'BLOQUEADO','failure_signature':'SCHEDULER_LAUNCHER_CUSTODY','failure_stage':stage}))
    raise SystemExit(1)
raise SystemExit(main())
'''


# Exact #1144 initial bootstrap launcher bytes (Promote #183).
BOOTSTRAP_LAUNCHER_FIXTURE = r'''#!/usr/bin/python3
import fcntl,json,os,pathlib,pwd,re,stat,sys
try:
    p=pwd.getpwuid(os.getuid()); assert p.pw_uid>0
    state=pathlib.Path(p.pw_dir)/'.local/state/porota-rc6'
    assert not any(x.is_symlink() for x in (state,*state.parents))
    meta=state.stat(); assert meta.st_uid==p.pw_uid and stat.S_ISDIR(meta.st_mode) and not meta.st_mode&0o077
    lock=os.open(state/'deploy.lock',os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    meta=os.fstat(lock); assert stat.S_ISREG(meta.st_mode) and meta.st_uid==p.pw_uid and meta.st_nlink==1 and not meta.st_mode&0o077
    try: fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({'schema':'porota.rootless.job.v1','state':'SKIPPED','failure_signature':'DEPLOY_IN_PROGRESS'}))
        raise SystemExit(0)
    # Keep lock open through source selection, import, the job and postflight.
    current=state/'current.json'
    fd=os.open(current,os.O_RDONLY|os.O_NOFOLLOW); meta=os.fstat(fd)
    assert stat.S_ISREG(meta.st_mode) and meta.st_uid==p.pw_uid and meta.st_nlink==1 and not meta.st_mode&0o077 and meta.st_size<131072
    raw=os.read(fd,131073); os.close(fd); data=json.loads(raw)
    sha=data.get('source_sha',''); assert re.fullmatch('[0-9a-f]{40}',sha)
    source=state/'releases'/sha/'source'
    for directory in (state/'releases',source.parent,source):
        assert not directory.is_symlink()
        meta=directory.stat(); assert stat.S_ISDIR(meta.st_mode) and meta.st_uid==p.pw_uid and not meta.st_mode&0o022
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_jobs import main
except Exception:
    print(json.dumps({'schema':'porota.rootless.job.v1','state':'BLOQUEADO','failure_signature':'SCHEDULER_LAUNCHER_CUSTODY'}))
    raise SystemExit(79)
raise SystemExit(main())
'''


class FairAdmissionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.identity = host.Identity(os.getuid(), os.getgid(), "test", Path(temporary.name))
        host.private_dir(self.identity.state)
        with host.user_lock(self.identity.state / "deploy.lock"):
            pass

    def test_writer_drains_pre_admitted_reader_and_excludes_direct_arrivals(self):
        path = self.identity.state / "deploy.lock"
        fd = host.private_lock_fd(path, self.identity.uid)
        entered, release = threading.Event(), threading.Event()
        errors = []
        def writer():
            try:
                with host.deploy_owner_lock(self.identity, wait_seconds=4, admission=True):
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError("test writer timed out")
            except BaseException as exc:
                errors.append(exc)
        thread = threading.Thread(target=writer)
        fcntl.flock(fd, fcntl.LOCK_SH)
        token = jobs._LAUNCHER_FD.set(fd)
        thread.start()
        try:
            # Wait until writer has closed admission but cannot yet take EX.
            deadline = time.monotonic() + 2
            while True:
                try:
                    with host.user_lock(self.identity.state / host.DEPLOY_ADMISSION_LOCK):
                        pass
                except host.Hold as exc:
                    self.assertEqual(str(exc), "OWNER_BUSY")
                    break
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.005)
            self.assertFalse(entered.is_set())
            # The outer launcher SH is still valid; a nested scheduler call
            # must complete while the writer waits, instead of deadlocking.
            with jobs.scheduler_lock(self.identity):
                self.assertFalse(entered.is_set())
            jobs._LAUNCHER_FD.reset(token)
            token = None
            with self.assertRaisesRegex(host.Hold, "DEPLOY_IN_PROGRESS"):
                with jobs.scheduler_lock(self.identity):
                    self.fail("new reader passed closed admission")
            # A separate process exercises the same kernel flock boundary.
            command = [sys.executable, "-c",
                "import os,sys; from pathlib import Path; "
                "from scripts import porota_rootless_host as h, porota_rootless_jobs as j; "
                "i=h.Identity(os.getuid(),os.getgid(),'test',Path(sys.argv[1])); "
                "exec(\"try:\\n with j.scheduler_lock(i): print('ENTERED')\\nexcept h.Hold as e: print(str(e))\")",
                str(self.identity.home)]
            child = subprocess.run(command, text=True, capture_output=True, timeout=2)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(child.stdout.strip(), "DEPLOY_IN_PROGRESS")
        finally:
            if token is not None:
                jobs._LAUNCHER_FD.reset(token)
            os.close(fd)
            acquired = entered.wait(2)
            release.set()
            thread.join(4)
        self.assertTrue(acquired)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        with jobs.scheduler_lock(self.identity):
            pass  # admission opens when writer exits

    def test_timed_out_writer_never_steals_shared_lock_and_reopens_admission(self):
        with jobs.scheduler_lock(self.identity):
            with self.assertRaisesRegex(host.Hold, "OWNER_BUSY"):
                with host.deploy_owner_lock(self.identity, wait_seconds=.05, admission=True):
                    self.fail("writer displaced live reader")
            with jobs.scheduler_lock(self.identity):
                pass

    def test_gate_disabled_preserves_legacy_reader_admission(self):
        with host.user_lock(self.identity.state / host.DEPLOY_ADMISSION_LOCK):
            # Main EX is independent; known v1 or outside CLOSED never relies
            # on the intent gate. No bypass of the main mutex.
            with host.deploy_owner_lock(self.identity, wait_seconds=0, admission=False):
                with self.assertRaisesRegex(host.Hold, "DEPLOY_IN_PROGRESS"):
                    with jobs.scheduler_lock(self.identity):
                        self.fail("reader displaced main EX")

    def test_admission_rejects_hardlink_and_alias(self):
        target = self.identity.state / "foreign-lock"
        host.atomic_write(target, b"")
        admission = self.identity.state / host.DEPLOY_ADMISSION_LOCK
        os.link(target, admission)
        with self.assertRaisesRegex(host.Hold, "SCHEDULER_LOCK_UNSAFE"):
            with jobs.scheduler_lock(self.identity):
                self.fail("hardlinked lock accepted")
        admission.unlink()
        admission.symlink_to(target)
        with self.assertRaises(host.Hold):
            with jobs.scheduler_lock(self.identity):
                self.fail("aliased lock accepted")

    def test_launcher_upgrade_only_accepts_exact_old_or_new_bytes(self):
        path = self.identity.state / host.SCHEDULER_LAUNCHER
        legacy = LEGACY_LAUNCHER_FIXTURE.encode()
        self.assertEqual(hashlib.sha256(legacy).hexdigest(), host.LEGACY_LAUNCHER_SHA256)
        host.atomic_write(path, legacy)
        plan, target = host.scheduler_launcher_plan(self.identity)
        self.assertEqual(plan["sha256"], host.LEGACY_LAUNCHER_SHA256)
        with host.deploy_owner_lock(self.identity, wait_seconds=0, admission=False):
            receipt = host.install_scheduler_launcher(self.identity, plan)
        self.assertTrue(receipt["updated"])
        self.assertEqual(path.read_bytes(), target)
        next_plan, _ = host.scheduler_launcher_plan(self.identity)
        with host.deploy_owner_lock(self.identity, wait_seconds=0, admission=True):
            self.assertFalse(host.install_scheduler_launcher(self.identity, next_plan)["updated"])
        host.atomic_write(path, b"unreviewed")
        with self.assertRaisesRegex(host.Hold, "SCHEDULER_LAUNCHER_UNKNOWN"):
            host.scheduler_launcher_plan(self.identity)

    def test_initial_bootstrap_launcher_upgrade_is_exact_and_idempotent(self):
        path = self.identity.state / host.SCHEDULER_LAUNCHER
        old = BOOTSTRAP_LAUNCHER_FIXTURE.encode()
        self.assertEqual(hashlib.sha256(old).hexdigest(), host.BOOTSTRAP_LAUNCHER_SHA256)
        host.atomic_write(path, old)
        plan, target = host.scheduler_launcher_plan(self.identity)
        self.assertEqual(plan["sha256"], host.BOOTSTRAP_LAUNCHER_SHA256)
        with host.deploy_owner_lock(self.identity, wait_seconds=0, admission=False):
            self.assertTrue(host.install_scheduler_launcher(self.identity, plan)["updated"])
        self.assertEqual(path.read_bytes(), target)

    def test_readonly_launcher_upgrades_exact_writer_intent_v2_and_provisions_gate(self):
        path = self.identity.state / host.SCHEDULER_LAUNCHER
        old = jobs.LAUNCHER.replace(
            "def lock_file(path,uid):\n    assert not any(x.is_symlink() for x in (path,*path.parents))\n"
            "    # SH locks need only read access. Hardened report units have a read-only\n"
            "    # home namespace; only the deploy owner may provision admission.\n"
            "    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)",
            "def lock_file(path,uid,create=False):\n    assert not any(x.is_symlink() for x in (path,*path.parents))\n"
            "    flags=(os.O_RDWR|os.O_CREAT) if create else os.O_RDONLY\n"
            "    fd=os.open(path,flags|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)"
        ).replace("admission=lock_file(state/'deploy-admission.lock',p.pw_uid)",
                  "admission=lock_file(state/'deploy-admission.lock',p.pw_uid,True)").encode()
        self.assertEqual(hashlib.sha256(old).hexdigest(), host.WRITER_INTENT_V2_LAUNCHER_SHA256)
        host.atomic_write(path, old)
        self.assertFalse((self.identity.state / host.DEPLOY_ADMISSION_LOCK).exists())
        plan, target = host.scheduler_launcher_plan(self.identity)
        with host.deploy_owner_lock(self.identity, wait_seconds=0, admission=False):
            result = host.install_scheduler_launcher(self.identity, plan)
        self.assertTrue(result["updated"])
        self.assertTrue((self.identity.state / host.DEPLOY_ADMISSION_LOCK).is_file())
        self.assertEqual(path.read_bytes(), target)
        next_plan, _ = host.scheduler_launcher_plan(self.identity)
        with host.deploy_owner_lock(self.identity, wait_seconds=0, admission=True):
            self.assertFalse(host.install_scheduler_launcher(self.identity, next_plan)["updated"])

    def test_v2_launcher_can_execute_predecessor_module_without_new_api(self):
        sha = "a" * 40
        state = self.identity.state
        base = state / "releases" / sha / "source" / "scripts"
        base.mkdir(parents=True, mode=0o700)
        (base / "__init__.py").write_text("")
        (base / "porota_rootless_jobs.py").write_text("def main():\n print('LEGACY_OK')\n return 0\n")
        host.write_json(state / "current.json", {"source_sha": sha})
        host.atomic_write(state / host.SCHEDULER_LAUNCHER, jobs.LAUNCHER.encode())
        with host.user_lock(state / host.DEPLOY_ADMISSION_LOCK):
            pass
        code = ("import os,pwd,pathlib,sys,types; "
                "pwd.getpwuid=lambda uid:types.SimpleNamespace(pw_uid=uid,pw_dir=sys.argv[1]); "
                "p=pathlib.Path(sys.argv[2]); exec(compile(p.read_bytes(),str(p),'exec'))")
        child = subprocess.run([sys.executable, "-I", "-B", "-c", code,
                str(self.identity.home), str(state / host.SCHEDULER_LAUNCHER)],
                text=True, capture_output=True, timeout=3)
        if os.getuid() == 0:
            # Even a complete, otherwise valid predecessor fixture must not
            # be imported under namespace UID0. Keep positive compatibility
            # coverage in the ordinary nonroot exact-image suite.
            self.assertEqual(child.returncode, 1, child.stdout + child.stderr)
            failure = json.loads(child.stdout)
            self.assertEqual(failure["state"], "BLOQUEADO")
            self.assertEqual(failure["failure_signature"], "SCHEDULER_LAUNCHER_CUSTODY")
            self.assertEqual(failure["failure_stage"], "IDENTITY")
            self.assertNotIn("LEGACY_OK", child.stdout)
            return
        self.assertEqual(child.returncode, 0, child.stdout + child.stderr)
        self.assertEqual(child.stdout.strip(), "LEGACY_OK")

    def test_launcher_upgrade_refuses_same_content_inode_replacement(self):
        path = self.identity.state / host.SCHEDULER_LAUNCHER
        host.atomic_write(path, LEGACY_LAUNCHER_FIXTURE.encode())
        plan, _ = host.scheduler_launcher_plan(self.identity)
        host.atomic_write(path, LEGACY_LAUNCHER_FIXTURE.encode())
        with host.deploy_owner_lock(self.identity, wait_seconds=0, admission=False):
            with self.assertRaisesRegex(host.Hold, "SCHEDULER_LAUNCHER_CHANGED"):
                host.install_scheduler_launcher(self.identity, plan)
        self.assertEqual(path.read_bytes(), LEGACY_LAUNCHER_FIXTURE.encode())


class SchedulerMigrationTests(unittest.TestCase):
    """The fake host includes functional timers, companions and quarantined units."""
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.identity = host.Identity(os.getuid(), os.getgid(), "porotaadmin", self.root / "home")
        self.source = Path(__file__).resolve().parents[1]
        self.name = "porota-snapshot-postclose-rc6.service"
        self.timer = self.name.replace(".service", ".timer")
        self.fragment = "/etc/systemd/system/" + self.name
        self.files = {self.fragment: (self.source / "systemd" / self.name).read_bytes()}
        self.rows = [self.row(self.name, "ACTIVE_SERVICE", active="failed"),
                     self.row(self.timer, "ACTIVE_TIMER", active="active", enabled="enabled"),
                     self.row("porota-runtime-evidence-rc6.service", "ACTIVE_SERVICE", active="active"),
                     self.row("porota-iol-oauth-health-rc6.timer", "ACTIVE_TIMER", active="active", enabled="enabled"),
                     self.row("porota-critical-approval-rc6.service", "UNKNOWN", active="active", enabled="enabled"),
                     self.row("porota-critical-github-proxy-rc6.service", "UNKNOWN", active="active", enabled="enabled"),
                     self.row("porota-contract-evidence-rc6.service", "UNKNOWN"),
                     self.row("porota-history-postclose-rc6.service", "QUARANTINED_SERVICE")]
        self.rows[-1]["DropInPaths"] = "/etc/systemd/system/porota-history-postclose-rc6.service.d/90-pii-watch-isolation.conf"
        self.calls = []

    def row(self, name, role, active="inactive", enabled="static"):
        return {"name": name, "policy_role": role, "LoadState": "loaded", "ActiveState": active,
                "UnitFileState": enabled, "DropInPaths": "", "FragmentPath": "/etc/systemd/system/" + name}

    def fake_run(self, command, **kwargs):
        self.calls.append(command)
        output = ""
        if "/usr/bin/systemd-run" in command:
            self.assertIn("ProtectHome=tmpfs", command)
            self.assertIn("NoNewPrivileges=yes", command)
            output = json.dumps({"uid": self.identity.uid, "rootless": True})
        elif setup.INSTALL_UNITS in command:
            installed = []
            for item in json.loads(command[-2]):
                path = "/etc/systemd/system/" + item["unit"]
                self.assertEqual(self.digest(Path(path)), item["fragment_sha256"])
                self.files[path] = base64.b64decode(item["content"])
                installed.append({"unit": item["unit"], "fragment_sha256": self.digest(Path(path)),
                                  "preserved_dropins": item["dropins"]})
            output = json.dumps(installed)
        elif "show" in command:
            name = command[command.index("show") + 1]
            if "--property=User,Group,ProtectHome,DynamicUser,After,Wants,Requires" in command:
                output = "User=\nGroup=\nProtectHome=no\nDynamicUser=no\nAfter=docker.service\nRequires=docker.service\n"
            elif "--property=ActiveState,UnitFileState" in command:
                row = next(row for row in self.rows if row["name"] == name)
                output = "ActiveState=" + row["ActiveState"] + "\nUnitFileState=" + row["UnitFileState"]
            else:
                row = next(row for row in self.rows if row["name"] == name)
                output = self.files["/etc/systemd/system/" + name].decode() + "\nDropInPaths=" + row["DropInPaths"]
        elif "stop" in command or "start" in command:
            action = "stop" if "stop" in command else "start"
            next(row for row in self.rows if row["name"] == command[-1])["ActiveState"] = "inactive" if action == "stop" else "active"
        elif "daemon-reload" not in command:
            raise AssertionError(command)
        return subprocess.CompletedProcess(command, 0, output, "")

    def digest(self, path):
        return hashlib.sha256(self.files[str(path)]).hexdigest()

    def plan(self):
        return setup.SchedulerPlan(Path("/opt/porota-trading"), self.source, self.identity,
            {"units": self.rows}, self.digest, run=self.fake_run, source_sha="a" * 40)

    def test_migration_keeps_calendars_host_services_and_companions_and_restores_exact_timer(self):
        plan = self.plan()
        original = self.files[self.fragment]
        result = plan.quiesce()
        self.assertEqual(result["state"], "QUIESCENT")
        installed = self.files[self.fragment].decode()
        self.assertNotIn("docker.service", installed)
        self.assertIn("/usr/sbin/runuser -u porotaadmin -- /usr/bin/env -i", installed)
        self.assertIn("POROTA_RUNTIME_BACKEND=ROOTLESS", installed)
        for line in original.decode().splitlines():
            if not line.startswith(("After=", "Requires=", "ExecStart=")):
                self.assertIn(line, installed)
        self.assertEqual(result["paused_timers"], [self.timer])
        self.assertEqual(plan.restore()["restored_timers"], [self.timer])
        mutations = [command for command in self.calls if command[0] == setup.SUDO and setup.SYSTEMCTL in command]
        touched = {command[-1] for command in mutations if command[-1] != "daemon-reload"}
        self.assertEqual(touched, {self.name, self.timer})
        self.assertFalse(any("disable" in command or "enable" in command or "restart" in command for command in mutations))

    def test_failed_transition_reentry_keeps_the_original_timer_restore_obligation(self):
        plan = self.plan()
        plan.quiesce()
        self.assertEqual(self.rows[1]["ActiveState"], "inactive")
        reentry = self.plan()
        self.assertEqual(reentry.receipt["planned_pauses"], [self.timer])
        reentry.quiesce()
        reentry.restore()
        self.assertEqual(self.rows[1]["ActiveState"], "active")

    def test_existing_snapshot_post_hook_bytes_and_root_identity_are_preserved(self):
        path = self.fragment + ".d/90-private-site-archive.conf"
        raw = b"[Service]\nExecStartPost=-/opt/porota-private-snapshot/archive_snapshot.sh postclose\n"
        self.files[path] = raw
        self.rows[0]["DropInPaths"] = path
        original_stat, original_read = Path.stat, host.read_regular
        def metadata(value, *args, **kwargs):
            if str(value) == path:
                return os.stat_result((0o100644, 1, 1, 1, 0, 0, len(raw), 0, 0, 0))
            return original_stat(value, *args, **kwargs)
        def read(value, *args):
            return self.files[path] if str(value) == path else original_read(value, *args)
        with patch.object(Path, "stat", metadata), patch.object(host, "read_regular", side_effect=read):
            plan = self.plan()
            plan.quiesce()
            plan.restore()
            self.assertEqual(self.files[path], raw)
            self.assertNotIn("\nUser=", self.files[self.fragment].decode())
            self.files[path] = b"[Service]\nExecStart=/opt/other/needed-function\n"
            with self.assertRaisesRegex(host.Hold, "SCHEDULER_EXECSTART_OVERRIDE_NEEDS_REVIEW"):
                self.plan()

    def test_unknown_active_function_blocks_before_any_mutation(self):
        self.rows.append(self.row("porota-unreviewed-rc6.service", "UNKNOWN", active="active"))
        with self.assertRaisesRegex(host.Hold, "LEGACY_FUNCTIONAL_UNIT_NEEDS_ROOTLESS_SUCCESSOR"):
            self.plan()
        self.assertFalse(any(command[0] == setup.SUDO for command in self.calls))

    def test_introspection_masks_other_homes_and_probes_only_exact_private_binds(self):
        name = jobs.INTROSPECTION
        path = "/etc/systemd/system/" + name
        self.files[path] = (self.source / "systemd" / name).read_bytes()
        self.rows.append(self.row(name, "ACTIVE_SERVICE"))
        plan = self.plan()
        receipt = plan.quiesce()
        installed = self.files[path].decode()
        self.assertIn("ProtectHome=tmpfs\n", installed)
        self.assertNotIn("ProtectHome=read-only", installed)
        self.assertIn("ProtectSystem=strict", installed)
        self.assertIn("SuccessExitStatus=2", installed)
        self.assertEqual(set(receipt["private_namespace"]["binds"]), {
            str(self.identity.state), str(self.identity.socket),
            str(self.identity.home / ".config/porota-rc6/client")})
        self.assertEqual(receipt["private_namespace"]["state"], "PROBED")
        probe = next(index for index, command in enumerate(self.calls) if "/usr/bin/systemd-run" in command)
        stopped = next(index for index, command in enumerate(self.calls) if "stop" in command)
        self.assertLess(probe, stopped)

    def test_missing_inmarket_baseline_is_recorded_without_inventing_one_or_blocking_migration(self):
        def unavailable(command, **kwargs):
            self.calls.append(command)
            return subprocess.CompletedProcess(command, 0, '{"state":"NO_VERIFICADO"}', "")
        result = setup.prepare_inmarket_baseline(self.identity, run=unavailable)
        self.assertEqual(result["state"], "NO_VERIFICADO")
        self.assertFalse((self.identity.state / "inmarket-baseline-20260917").exists())
        self.assertTrue(all(set(command).isdisjoint({"stop", "start", "rm", "chown"}) for command in self.calls))

    def test_existing_inmarket_baseline_is_copied_exactly_without_value_in_receipt(self):
        raw = b"123456789\n"
        def existing(command, **kwargs):
            return subprocess.CompletedProcess(command, 0,
                json.dumps({"state": "OBSERVED", "raw": base64.b64encode(raw).decode()}), "")
        result = setup.prepare_inmarket_baseline(self.identity, run=existing)
        self.assertEqual((self.identity.state / "inmarket-baseline-20260917").read_bytes(), raw)
        self.assertEqual(result["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertNotIn(raw.decode().strip(), json.dumps(result))

    def test_quarantined_a3_template_is_inert_only_when_all_actual_timers_are_masked(self):
        self.rows.append({"name": "porota-a3-history-rc6@.service", "status": "NO_VERIFICADO", "policy_role": "ACTIVE_SERVICE"})
        for phase in ("daily", "reconcile", "weekend"):
            row = self.row("porota-a3-history-" + phase + "-rc6.timer", "QUARANTINED_TIMER", enabled="masked")
            row["LoadState"] = "masked"
            self.rows.append(row)
        plan = self.plan()
        self.assertIn("porota-a3-history-rc6@.service", plan.receipt["preserved_inert_units"])
        self.rows[-1]["ActiveState"] = "active"
        with self.assertRaisesRegex(host.Hold, "LEGACY_UNIT_STATE_UNVERIFIED"):
            self.plan()


if __name__ == "__main__":
    unittest.main()
