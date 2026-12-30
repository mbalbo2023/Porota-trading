"""Failure reason survives the existing relay, never changes the RED verdict."""
from contextlib import nullcontext, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import rc6_fund_release_failure as protocol
from scripts import rc6_iol_observation_collect as collector
from scripts import porota_rootless_jobs as jobs
from scripts import rc6_rca_typed_receipts as typed
from scripts import rc6_source_cycle_dispatch as cycle


class FundFailureTests(unittest.TestCase):
    def child(self, code, text):
        return subprocess.CompletedProcess((), code, stdout=text)

    def test_actual_writer_root_refuses_existing_legacy_file_no_read_delete_or_provider(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            old = root/"iol_shadow_latest.json"
            original = b"historical bytes, not current observation"
            old.write_bytes(original)
            output = io.StringIO()
            with patch.object(collector, "DEFAULT_ROOT", root), \
                    patch.dict(os.environ, {"POROTA_IOL_OBSERVATION_MODE":"OBSERVE_ONLY"}, clear=True), \
                    patch.object(collector.family_reference, "fund_daily_read_due") as plan, \
                    patch.object(collector, "IOLGatewayReferenceClient") as gateway, redirect_stdout(output):
                code = collector.collect_funds(max_steps=64)
            self.assertEqual(code, 2)
            plan.assert_not_called()
            gateway.assert_not_called()
            self.assertEqual(old.read_bytes(), original)
            self.assertEqual(output.getvalue(), protocol.PREFIX+"OBSERVATION_CUSTODY_REQUIRED\n")
            self.assertEqual(protocol.failure_signature(self.child(code, output.getvalue())),
                             "FCI_RELEASE_SOURCE_OBSERVATION_CUSTODY_REQUIRED")
            self.assertNotIn(str(root), output.getvalue())

    def test_negative_fixture_scope_is_exact_only(self):
        from scripts import rc6_retired_component_guard as guard
        path = Path(__file__)
        rel = "tests/" + path.name
        source = path.read_text()
        reviewed, valid = guard.negative_scope_custody(rel, source)
        self.assertTrue(valid)
        self.assertTrue(reviewed)
        original = "historical bytes, not current observation"
        mutated = source.replace(original, "different historical evidence", 1)
        self.assertEqual(guard.negative_scope_custody(rel, mutated), (set(), False))
        self.assertEqual(guard.scan(path.parent.parent, [rel]), [])

    def test_dispatch_exit_reasons_exact_and_no_collect_on_failed_admission(self):
        options = SimpleNamespace(oauth_health=False, verify_rest=False, funds_only=True,
                                  pending_funds_only=False, max_fund_steps=64)
        clock = 1_000_000_000
        for ticket, expected_code, expected, claim, lock in (
            ("INVALID", 78, "DISPATCH_INVALID", True, None),
            (f"{clock},110", 78, "DISPATCH_BUDGET_MISMATCH", True, None),
            (f"{clock+10},300", 124, "DISPATCH_EXPIRED", True, None),
            (f"{clock},300", 75, "DISPATCH_ALREADY_CLAIMED", False, None),
            (f"{clock},300", 75, "COLLECTOR_OWNER_BUSY", True, cycle.SourceCycleBlocked("SOURCE_CYCLE_LOCK_BUSY")),
            (f"{clock},300", 78, "COLLECTOR_OWNER_UNSAFE", True, cycle.SourceCycleBlocked("PRIVATE_BAD_LOCK")),
        ):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as work:
                emitted = io.StringIO()
                lock_mock = Mock(side_effect=lock, return_value=nullcontext()) if lock else Mock(return_value=nullcontext())
                with patch.object(collector, "_CUSTODY", Path(work)/"custody"), \
                        patch.dict(os.environ, {"POROTA_IOL_COLLECTOR_DISPATCH":ticket}), \
                        patch.object(collector, "monotonic_ns", return_value=clock), \
                        patch.object(collector, "_claim_dispatch", return_value=claim), \
                        patch.object(cycle, "source_cycle_lock", lock_mock), \
                        patch.object(collector, "collect_funds") as collect, redirect_stdout(emitted):
                    result = collector._run_collector(options)
                collect.assert_not_called()
                self.assertEqual(result, expected_code)
                self.assertEqual(emitted.getvalue(), protocol.PREFIX+expected+"\n")
                self.assertEqual(protocol.failure_signature(self.child(result, emitted.getvalue())),
                                 protocol.SIGNATURE_PREFIX+expected)
                self.assertNotIn("PRIVATE_BAD_LOCK", emitted.getvalue())

    def test_unknown_duplicate_mismatch_extra_and_nonfailure_never_become_signature(self):
        valid = protocol.PREFIX+"OBSERVATION_CUSTODY_REQUIRED\n"
        for code, value in ((0,valid), (75,valid), (2,valid+valid), (2,valid+"PRIVATE"),
                            (2,"PRIVATE\n"+valid), (2,protocol.PREFIX+"PRIVATE"),
                            (2,"x"*512), (True,valid), (2,None)):
            with self.subTest(code=code):
                self.assertEqual(protocol.failure_signature(self.child(code,value)), protocol.UNKNOWN)
        self.assertEqual(protocol.failure_signature(self.child(2,valid)),
                         "FCI_RELEASE_SOURCE_OBSERVATION_CUSTODY_REQUIRED")

    def test_family_collection_exception_remains_exit2_no_private_payload(self):
        with tempfile.TemporaryDirectory() as work:
            emitted = io.StringIO()
            owner = Mock()
            client = Mock()
            client.owner_status.return_value = owner
            with patch.object(collector, "DEFAULT_ROOT", Path(work)), \
                    patch.dict(os.environ, {"POROTA_IOL_OBSERVATION_MODE":"OBSERVE_ONLY"}, clear=True), \
                    patch.object(collector.family_reference, "fund_daily_read_due", return_value={"due":True}), \
                    patch.object(collector, "IOLGatewayReferenceClient", return_value=client), \
                    patch.object(collector.family_reference, "collect", side_effect=ValueError("PRIVATE_PROVIDER")) as family, \
                    redirect_stdout(emitted):
                result = collector.collect_funds(max_steps=64)
            self.assertEqual(result, 2)
            family.assert_called_once()
            self.assertEqual(emitted.getvalue(), protocol.PREFIX+"FAMILY_COLLECTION_VALUE_ERROR\n")

    def test_rootless_release_stops_before_native_and_learning_on_every_failed_child(self):
        current = {"database":{"identity":"fixture"}, "market_provider":"IOL_REST"}
        manager = SimpleNamespace(docker=Mock())
        for code, reason, text in (
            (2, "FCI_RELEASE_SOURCE_OBSERVATION_CUSTODY_REQUIRED", protocol.PREFIX+"OBSERVATION_CUSTODY_REQUIRED\n"),
            (75, "FCI_RELEASE_SOURCE_COLLECTOR_OWNER_BUSY", protocol.PREFIX+"COLLECTOR_OWNER_BUSY\n"),
            (75, protocol.UNKNOWN, protocol.PREFIX+"OBSERVATION_CUSTODY_REQUIRED\n"),
        ):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as work:
                identity = SimpleNamespace(state=Path(work))
                with patch.object(jobs, "scheduler_lock", return_value=nullcontext()), \
                        patch.object(jobs, "verified_host", return_value=(manager,current,None)), \
                        patch.object(jobs, "database_snapshot", return_value=current["database"]), \
                        patch.object(cycle, "source_cycle_lock", return_value=nullcontext()), \
                        patch.object(jobs, "_observer_iol_job", return_value=self.child(code,text)) as trigger:
                    with self.assertRaisesRegex(jobs.Hold, reason):
                        jobs.run_release_evidence(root=Path(work),identity=identity)
                trigger.assert_called_once()
                self.assertEqual(trigger.call_args.kwargs["timeout"], 300)
                manager.docker.command_result.assert_not_called()

    def test_typed_rca_only_with_exact_blocked_physical_boundary_and_allowlisted_reason(self):
        receipt = {"schema": typed.DEPLOY, "source_sha":"a"*40, "source_tree":"b"*40,
                   "image_id":"sha256:"+"c"*64, "attempt":"90001-1", "state":"BLOQUEADO",
                   "phase":"COMPLETE", "transport_failure":"RELEASE_EVIDENCE_REFRESH_INCOMPLETE",
                   "real_orders_sent":0, "deployment_phases":{
                        "physical_installation":{"state":"DESPLEGADO"},
                        "initial_health":{"state":"VALIDADO_RUNTIME"},
                        "integral_audit":{"state":"NO_VERIFICADO"}},
                   "release_evidence":{"state":"NO_VERIFICADO","role":"release_evidence",
                     "source":"RC6_RELEASE_EVIDENCE","exit_code":1,
                     "reason":"FCI_RELEASE_SOURCE_OBSERVATION_CUSTODY_REQUIRED"}}
        def normalize(value):
            raw=json.dumps(value).encode()
            meta={"run_id":90001,"run_attempt":1,"job_id":100001,"source_sha":value["source_sha"],
                  "source_tree":value["source_tree"],"image_id":value["image_id"],
                  "timestamp_utc":"2026-12-30T14:01:29Z","evidence_sha256":hashlib.sha256(raw).hexdigest()}
            return typed.normalize(raw,meta)["events"]
        events=normalize(receipt)
        self.assertEqual(len(events),1)
        self.assertEqual(events[0]["component"],"fci_release_source")
        self.assertEqual(events[0]["error_code"],receipt["release_evidence"]["reason"])
        for change in (lambda r:r.update(real_orders_sent=1), lambda r:r.update(phase="PREFLIGHT"),
                       lambda r:r["release_evidence"].update(reason=protocol.UNKNOWN),
                       lambda r:r["release_evidence"].update(reason="PRIVATE_UNKNOWN"),
                       lambda r:r["release_evidence"].update(extra="PRIVATE"),
                       lambda r:r["release_evidence"].update(exit_code=True),
                       lambda r:r["deployment_phases"]["initial_health"].update(state="NO_VERIFICADO")):
            invalid=deepcopy(receipt)
            change(invalid)
            result=normalize(invalid)
            self.assertFalse(any(e["component"]=="fci_release_source" for e in result))
            self.assertNotIn("PRIVATE", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
