"""A504 bounded/offhost tests; never invoke systemctl, journalctl, SSH or DB."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/rc6_a504_systemd_cadence_ro.py"
SOURCE_LAYOUT_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/rc6_a420_primary_source_layout_ro.py"
WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/rc6-a420-primary-source-layout-readonly.yml"
spec = importlib.util.spec_from_file_location("a504", SCRIPT)
assert spec and spec.loader
a504 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a504)
source_spec = importlib.util.spec_from_file_location("a420_source_layout", SOURCE_LAYOUT_SCRIPT)
assert source_spec and source_spec.loader
a420 = importlib.util.module_from_spec(source_spec)
source_spec.loader.exec_module(a420)
ART = ZoneInfo("America/Argentina/Buenos_Aires")


def art(y=2026, m=11, d=3, h=11, minute=0, second=0):
    return datetime(y, m, d, h, minute, second, tzinfo=ART).astimezone(timezone.utc)


def host(*, last_trigger_us=9_990_000_000, last_exit_us=9_995_000_000,
         service_result="success", active="active",
         schedule_parity_verified=False, clock_compatible=False):
    return {"query": "READ_ONLY", "timer_active": active, "service_result": service_result,
            "last_trigger_us": last_trigger_us, "last_exit_us": last_exit_us,
            "schedule_parity_verified": schedule_parity_verified,
            "clock_compatible": clock_compatible}


def sample_two(now, role="SOURCE_CYCLE"):
    mature = [s for s in a504.nominal_slots(role, now.astimezone(ART).date())
              if now - timedelta(minutes=a504.LOOKBACK_MINUTES) <= s <=
              now - timedelta(seconds=a504.MATURE_GRACE_SECONDS)]
    return (mature[-2] + timedelta(seconds=5), mature[-1] + timedelta(seconds=5))


class A504NominalTests(unittest.TestCase):
    def test_art_schedule_regular_has_450_nominal_one_minute_slots(self):
        slots = a504.nominal_slots("SOURCE_CYCLE", art().astimezone(ART).date())
        self.assertEqual(len(slots), 450)
        self.assertEqual(slots[0], art(h=10, minute=30))
        self.assertEqual(slots[-1], art(h=17, minute=59))
        self.assertNotIn(art(h=18), slots)

    def test_t1_after_17_is_source_cycle_not_global_public_republication(self):
        slots = a504.nominal_slots("SOURCE_CYCLE", art().astimezone(ART).date())
        self.assertIn(art(h=17, minute=45), slots)
        self.assertNotIn(art(h=18, minute=7), slots)

    def test_snapshot_com19031_skips_old_1708_and_retries_until_2220(self):
        slots = a504.nominal_slots("POSTCLOSE_SNAPSHOT", art().astimezone(ART).date())
        self.assertNotIn(art(h=17, minute=8), slots)
        self.assertIn(art(h=18, minute=8), slots)
        self.assertIn(art(h=22, minute=20), slots)
        self.assertNotIn(art(h=22, minute=50), slots)

    def test_weekend_and_predue_are_not_due(self):
        saturday = art(d=7, h=12)
        self.assertEqual(a504.nominal_slots("SOURCE_CYCLE", saturday.astimezone(ART).date()), ())
        r = a504.classify("SOURCE_CYCLE", art(h=10, minute=29), (), host(), boot_us=10_000_000_000)
        self.assertEqual(r["classification"], "NOT_DUE")


class A504ClassifyTests(unittest.TestCase):
    def test_a556_valid_journal_without_systemd_gate_is_not_a_missing_nominal_slot(self):
        now = art(h=11, minute=5)
        counts = dict(zip(a504.JOURNAL_COUNT_FIELDS, (1, 1, 1, 1)))
        result = a504.classify(
            "SOURCE_CYCLE", now, sample_two(now), {"query": "UNAVAILABLE"},
            boot_us=None, source="FRESH", journal_counts=counts)
        self.assertEqual(result["classification"], "NO_VERIFICADO")
        self.assertEqual(result["journal_metadata_state"], "MATCHING_NOT_EVALUATED")
        self.assertEqual(result["observed_distinct_slots"], 0)
        self.assertEqual(result["last_trigger_validation_state"], "MISSING_OR_INVALID")

    def test_a559_four_bounded_trigger_bins_reject_untrusted_types(self):
        examples = (
            (None, 100, "MISSING_OR_INVALID"),
            ("123", 100, "MISSING_OR_INVALID"),
            (-1, 100, "MISSING_OR_INVALID"),
            (True, 100, "MISSING_OR_INVALID"),
            (23.5, 100, "MISSING_OR_INVALID"),
            (1, None, "MISSING_OR_INVALID"),
            (1, 0, "MISSING_OR_INVALID"),
            (1, True, "MISSING_OR_INVALID"),
            (0, 100, "ZERO"),
            (101, 100, "EXCEEDS_BOOT"),
            (100, 100, "VALID"),
            (99, 100, "VALID"),
        )
        for trigger, boot, expected in examples:
            with self.subTest(trigger=trigger, boot=boot):
                state = a504.last_trigger_validation_state(trigger, boot)
                self.assertEqual(state, expected)
                self.assertIn(state, a504.LAST_TRIGGER_VALIDATION_STATES)
                self.assertNotIn("123", state)

    def test_a559_diagnostic_distinguishes_trigger_pre_match_failures(self):
        now = art(h=14, minute=36)
        sample = sample_two(now)
        counts = dict(zip(a504.JOURNAL_COUNT_FIELDS, (290, 58, 58, 58)))
        for trigger, expected in (
                (None, "MISSING_OR_INVALID"),
                ("unparsed-systemctl-string", "MISSING_OR_INVALID"),
                (0, "ZERO"),
                (10_000_000_001, "EXCEEDS_BOOT")):
            with self.subTest(expected=expected):
                actual = a504.classify(
                    "SOURCE_CYCLE", now, sample, host(last_trigger_us=trigger),
                    boot_us=10_000_000_000, source="PUBLIC_STALE_OR_MISSING",
                    journal_counts=counts)
                self.assertEqual(actual["last_trigger_validation_state"], expected)
                self.assertEqual(actual["journal_metadata_state"], "MATCHING_NOT_EVALUATED")
                self.assertEqual(actual["observed_distinct_slots"], 0)
                self.assertEqual(actual["classification"], "NO_VERIFICADO")
                self.assertEqual(actual["timer"], "active")
                self.assertEqual(actual["service"], "success")
                self.assertFalse(actual["full_day_cadence_certified"])

    def test_a559_valid_monotonic_value_does_not_certify_calendar_or_source(self):
        now = art(h=14, minute=36)
        counts = dict(zip(a504.JOURNAL_COUNT_FIELDS, (290, 58, 58, 58)))
        actual = a504.classify(
            "SOURCE_CYCLE", now, sample_two(now), host(), boot_us=10_000_000_000,
            source="UNKNOWN", journal_counts=counts)
        self.assertEqual(actual["last_trigger_validation_state"], "VALID")
        self.assertEqual(actual["journal_metadata_state"], "MATCHED_NOMINAL_SLOTS")
        self.assertEqual(actual["observed_distinct_slots"], 2)
        self.assertEqual(actual["classification"], "NO_VERIFICADO")
        self.assertFalse(actual["schedule_parity_verified"])
        self.assertFalse(actual["clock_compatible"])

    def test_recent_two_distinct_source_invocations_are_observations_only(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, sample_two(now), host(),
                          boot_us=10_000_000_000, source="FRESH")
        self.assertEqual(r["classification"], "RECENT_INVOCATIONS_OBSERVED")
        self.assertTrue(r["last_two_mature_distinct"])
        self.assertFalse(r["full_day_cadence_certified"])

    def test_missing_latest_slot_fails_closed_not_green(self):
        now = art(h=11, minute=5)
        old, new = sample_two(now)
        r = a504.classify("SOURCE_CYCLE", now, (old,), host(),
                          boot_us=10_000_000_000, source="FRESH")
        self.assertEqual(r["classification"], "NO_VERIFICADO")
        self.assertFalse(r["last_two_mature_distinct"])

    def test_same_slot_burst_cannot_impersonate_two_slots(self):
        now = art(h=11, minute=5)
        old, _ = sample_two(now)
        r = a504.classify("SOURCE_CYCLE", now,
                          (old, old + timedelta(seconds=1)), host(),
                          boot_us=10_000_000_000, source="FRESH")
        self.assertEqual(r["classification"], "NO_VERIFICADO")

    def test_current_timer_was_silent_after_multiple_due_slots(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, (),
                          host(last_trigger_us=9_000_000_000,
                               schedule_parity_verified=True, clock_compatible=True),
                          boot_us=12_000_000_000, source="UNKNOWN")
        self.assertEqual(r["classification"], "SCHEDULE_SILENT")

    def test_journal_unavailable_never_proves_schedule_silence(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, None,
                          host(last_trigger_us=9_000_000_000,
                               schedule_parity_verified=True, clock_compatible=True),
                          boot_us=12_000_000_000, source="UNKNOWN")
        self.assertEqual(r["classification"], "NO_VERIFICADO")
        self.assertFalse(r["journal_available"])

    def test_unverified_installed_calendar_never_proves_schedule_silence(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, (),
                          host(last_trigger_us=9_000_000_000,
                               schedule_parity_verified=False, clock_compatible=True),
                          boot_us=12_000_000_000, source="UNKNOWN")
        self.assertEqual(r["classification"], "NO_VERIFICADO")

    def test_unverified_clock_domain_never_proves_schedule_silence(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, (),
                          host(last_trigger_us=9_000_000_000,
                               schedule_parity_verified=True, clock_compatible=False),
                          boot_us=12_000_000_000, source="UNKNOWN")
        self.assertEqual(r["classification"], "NO_VERIFICADO")

    def test_recent_invocation_contradicts_stale_lasttrigger_and_fails_closed(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, sample_two(now),
                          host(last_trigger_us=9_000_000_000), boot_us=12_000_000_000,
                          source="UNKNOWN")
        self.assertEqual(r["classification"], "NO_VERIFICADO")

    def test_boot_shorter_than_lookback_cannot_prove_silence(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, (), host(last_trigger_us=1_000_000),
                          boot_us=2_000_000, source="UNKNOWN")
        self.assertEqual(r["classification"], "NO_VERIFICADO")

    def test_failed_recent_invocation_with_exit_after_trigger(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, sample_two(now),
                          host(service_result="exit-code"), boot_us=10_000_000_000,
                          source="STALE_OR_MISSING")
        self.assertEqual(r["classification"], "FAILED")

    def test_old_failure_cannot_be_assigned_to_recent_trigger(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, sample_two(now),
                          host(last_exit_us=8_000_000_000, service_result="exit-code"),
                          boot_us=10_000_000_000, source="STALE_OR_MISSING")
        self.assertEqual(r["classification"], "NO_SOURCE")

    def test_source_absent_after_recent_invocations_is_no_source_not_failed(self):
        now = art(h=11, minute=5)
        r = a504.classify("SOURCE_CYCLE", now, sample_two(now), host(),
                          boot_us=10_000_000_000, source="STALE_OR_MISSING")
        self.assertEqual(r["classification"], "NO_SOURCE")

    def test_stage_specific_stale_enums_keep_conservative_no_source_gate(self):
        now = art(h=11, minute=5)
        for state in ("PUBLIC_STALE_OR_MISSING", "EVIDENCE_STALE_OR_MISSING",
                      "BOTH_STALE_OR_MISSING"):
            with self.subTest(state=state):
                r = a504.classify("SOURCE_CYCLE", now, sample_two(now), host(),
                                  boot_us=10_000_000_000, source=state)
                self.assertEqual(r["classification"], "NO_SOURCE")
                self.assertIn(state, a504.SOURCE_CLASSES)
                self.assertFalse(r["full_day_cadence_certified"])

    def test_late_t1_not_due_must_not_be_mislabeled_no_source(self):
        now = art(h=17, minute=45)
        r = a504.classify("SOURCE_CYCLE", now, sample_two(now), host(),
                          boot_us=10_000_000_000, source="STALE_OR_MISSING")
        self.assertEqual(r["classification"], "NO_VERIFICADO")

    def test_eod_result_cannot_certify_source_content(self):
        now = art(h=19)
        r = a504.classify("EOD_LOCAL", now, sample_two(now, "EOD_LOCAL"),
                          host(), boot_us=10_000_000_000)
        self.assertEqual(r["classification"], "RECENT_INVOCATIONS_OBSERVED")
        self.assertEqual(r["source"], "NOT_APPLICABLE")
        self.assertFalse(r["full_day_cadence_certified"])


class A504MetadataTests(unittest.TestCase):
    def test_retired_unit_is_rejected_before_local_transport(self):
        # Exact dated unit identities are rejection-only.  They cannot
        # authorize systemctl, D-Bus, journalctl, or a native alias.
        retired = "porota-iol-shadow-collector-rc6"
        with patch.object(a504, "_run") as runner:
            for probe in (a504.inspect_systemd, a504._typed_timer_last_trigger,
                          a504._typed_timer_wake_system):
                with self.subTest(probe=probe.__name__), self.assertRaisesRegex(
                        ValueError, "^UNKNOWN_UNIT$"):
                    probe(retired)
            with self.assertRaisesRegex(ValueError, "^UNKNOWN_UNIT$"):
                a504.journal_invocations(retired + ".service", art())
            runner.assert_not_called()

    @staticmethod
    def _source_state(**changes):
        # Actual deployed producer contract, not an invented IOL-only clock.
        state = {"schema": "rc6.source-cycle-dispatch.v1", "session_date": "2026-11-03",
                 "last_public_success_at": "2026-11-03T13:59:30Z",
                 "last_evidence_success_at": "2026-11-03T13:57:00+00:00"}
        state.update(changes)
        return state

    def _inspect_source_state(self, state, at=None):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            path.write_text(json.dumps(state), encoding="utf-8")
            with patch.object(a504, "SOURCE_STATE", path):
                return a504._bounded_state_source(at or art(h=11))

    def test_a581_boot_coverage_strict_90m_uptime_not_calendar_or_full_day(self):
        window = a504.LOOKBACK_MINUTES * 60 * 1_000_000
        for value, expected in ((None, "UNKNOWN"), (0, "UNKNOWN"),
                                (-1, "UNKNOWN"), (True, "UNKNOWN"),
                                (float(window), "UNKNOWN"), ("5400000000", "UNKNOWN"),
                                (window - 1, "PARTIAL_90M"),
                                (window, "FULL_90M"), (window + 1, "FULL_90M")):
            with self.subTest(value=value):
                self.assertEqual(a504.boot_lookback_coverage(value), expected)

    def test_a581_source_buckets_preserve_90m_boundary_and_do_not_promise_parity(self):
        now = art(h=14, minute=36)
        triggered = sample_two(now)
        source_host = host()
        source_host["wake_system_state"] = "TRUE"
        actual = a504.classify("SOURCE_CYCLE", now, triggered, source_host,
                               boot_us=10_000_000_000, source="FRESH")
        self.assertEqual(actual["nominal_mature_slots"], 89)
        self.assertEqual(actual["expected_slot_buckets_30m"], [28, 30, 31])
        self.assertEqual(actual["matched_slot_buckets_30m"], [2, 0, 0])
        self.assertEqual(actual["observed_distinct_slots"], 2)
        self.assertEqual(actual["wake_system_state"], "TRUE")
        self.assertEqual(actual["effective_calendar_parity"], "UNKNOWN")
        self.assertEqual(actual["public_ttl_state"], "FRESH")
        self.assertEqual(actual["evidence_ttl_state"], "FRESH")
        self.assertFalse(actual["schedule_parity_verified"])
        self.assertFalse(actual["clock_compatible"])
        self.assertFalse(actual["full_day_cadence_certified"])

    def test_a581_stage_ttl_flags_derive_from_one_existing_source_class(self):
        for source, expected in (
            ("FRESH", ("FRESH", "FRESH")),
            ("PUBLIC_STALE_OR_MISSING", ("STALE_OR_MISSING", "FRESH")),
            ("EVIDENCE_STALE_OR_MISSING", ("FRESH", "STALE_OR_MISSING")),
            ("BOTH_STALE_OR_MISSING", ("STALE_OR_MISSING", "STALE_OR_MISSING")),
            ("STALE_OR_MISSING", ("UNKNOWN", "UNKNOWN")),
            ("UNKNOWN", ("UNKNOWN", "UNKNOWN")),
            ("NOT_APPLICABLE", ("NOT_APPLICABLE", "NOT_APPLICABLE")),
        ):
            with self.subTest(source=source):
                self.assertEqual(a504.stage_ttl_states(source), expected)
                actual = a504.classify("SOURCE_CYCLE", art(h=14, minute=36), (),
                                       host(), boot_us=10_000_000_000, source=source)
                self.assertEqual((actual["public_ttl_state"],
                                  actual["evidence_ttl_state"]), expected)

    def test_a581_typed_wake_system_boolean_only_not_calendar_parity(self):
        for raw, code in (("b true\n", "TRUE"), ("b false\n", "FALSE"),
                          ("b 1\n", "UNKNOWN"), ("b TRUE\n", "UNKNOWN"),
                          ("s true\n", "UNKNOWN"), ("b true trailing\n", "UNKNOWN"),
                          ("b true\nb false\n", "UNKNOWN"), ("", "UNKNOWN"),
                          ("b false\r\n", "UNKNOWN")):
            with self.subTest(raw=raw):
                def runner(args, **kwargs):
                    self.assertEqual(args[0:4], ["busctl", "--system", "--no-pager", "get-property"])
                    self.assertEqual(args[-2:], ["org.freedesktop.systemd1.Timer", "WakeSystem"])
                    self.assertIn("_2etimer", args[-3])
                    self.assertEqual(kwargs["timeout"], 3)
                    return subprocess.CompletedProcess(args, 0, raw, "")
                self.assertEqual(a504._typed_timer_wake_system(
                    "porota-iol-observation-rc6", runner=runner), code)
        with self.assertRaises(ValueError):
            a504._typed_timer_wake_system("untrusted.timer", runner=lambda *_a, **_k: None)
        def denied(args, **kwargs):
            return subprocess.CompletedProcess(args, 1, "b true\n", "denied")
        self.assertEqual(a504._typed_timer_wake_system(
            "porota-iol-observation-rc6", runner=denied), "UNKNOWN")

    def test_a591_oneshot_typed_duration_buckets_with_stable_invocation(self):
        base = a504.SOURCE_UNIT
        start = 20_000_000
        for active, exit_us, elapsed, expected in (
            ("activating", 15_000_000, 59_000_000, "IN_PROGRESS_LT_60S"),
            ("activating", 15_000_000, 60_000_000, "IN_PROGRESS_GE_60S_LT_120S"),
            ("activating", 15_000_000, 120_000_000, "IN_PROGRESS_GE_120S"),
            ("inactive", start + 59_000_000, 180_000_000, "LT_60S"),
            ("inactive", start + 60_000_000, 180_000_000, "GE_60S_LT_120S"),
            ("inactive", start + 120_000_000, 180_000_000, "GE_120S"),
        ):
            with self.subTest(active=active, elapsed=elapsed):
                fields = []
                def runner(args, **kwargs):
                    self.assertEqual(args[0:4], ["busctl", "--system", "--no-pager", "get-property"])
                    self.assertEqual(args[-3].endswith("_2eservice"), True)
                    self.assertEqual(kwargs["timeout"], 1)
                    fields.append(args[-1])
                    values = {"ExecMainStartTimestampMonotonic": f"t {start}\n",
                              "ExecMainExitTimestampMonotonic": f"t {exit_us}\n",
                              "ActiveState": f's "{active}"\n'}
                    return subprocess.CompletedProcess(args, 0, values[args[-1]], "")
                result = a504._service_duration_state(
                    base, active, runner=runner, monotonic_us=start + elapsed)
                self.assertEqual(result, expected)
                self.assertEqual(fields, ["ExecMainStartTimestampMonotonic",
                                          "ExecMainExitTimestampMonotonic",
                                          "ExecMainStartTimestampMonotonic", "ActiveState"])

    def test_a591_races_untyped_data_bad_clock_and_unknown_state_fail_closed(self):
        base = a504.SOURCE_UNIT
        def probe(active, responses, monotonic=140_000_000):
            sequence = iter(responses)
            def runner(args, **kwargs):
                self.assertEqual(kwargs["timeout"], 1)
                return subprocess.CompletedProcess(args, 0, next(sequence), "")
            return a504._service_duration_state(
                base, active, runner=runner, monotonic_us=monotonic)
        good = ["t 20000000\n", "t 10000000\n", "t 20000000\n", 's "activating"\n']
        for responses, state in (
            (["t 20000000\n", "t 10000000\n", "t 21000000\n", 's "activating"\n'], "activating"),
            (["t 20000000\n", "t 10000000\n", "t 20000000\n", 's "inactive"\n'], "activating"),
            (["s 20000000\n", *good[1:]], "activating"),
            (["t 20000000\n", "t 21000000\n", *good[2:]], "activating"),
            (["t 20000000\n", "t 10000000 trailing\n", *good[2:]], "inactive"),
            (["t 20000000\n", "t 10000000\n", "t 20000000\n", 's "inactive"\n'], "inactive"),
            (["t 20000000\n", "t 21000000\n", "t 20000000\n", 's "active"\n'], "inactive"),
            (["t 0\n", "t 0\n", "t 0\n", 's "activating"\n'], "activating"),
        ):
            with self.subTest(responses=responses, state=state):
                self.assertEqual(probe(state, responses), "UNKNOWN")
        self.assertEqual(probe("activating", good, monotonic=20_000_000), "UNKNOWN")
        self.assertEqual(probe("activating", good, monotonic=True), "UNKNOWN")
        self.assertEqual(a504._service_duration_state(base, "active", runner=lambda *_a, **_k: None),
                         "UNKNOWN")
        with self.assertRaises(ValueError):
            a504._service_duration_state("other-service", "activating", runner=lambda *_a, **_k: None)
        with self.assertRaises(ValueError):
            a504._service_property(base, "org.freedesktop.systemd1.Service", "Environment",
                                   runner=lambda *_a, **_k: None)
        def denied(args, **kwargs):
            return subprocess.CompletedProcess(args, 1, "t 20000000\n", "denied")
        self.assertEqual(a504._service_duration_state(base, "activating", runner=denied,
                                                       monotonic_us=140_000_000), "UNKNOWN")

    def test_a591_metadata_never_promotes_parity_or_source_on_duration(self):
        now = art(h=14, minute=36)
        service_host = host()
        service_host["service_duration_state"] = "IN_PROGRESS_GE_120S"
        result = a504.classify("SOURCE_CYCLE", now, sample_two(now), service_host,
                               boot_us=10_000_000_000, source="BOTH_STALE_OR_MISSING")
        self.assertEqual(result["service_duration_state"], "IN_PROGRESS_GE_120S")
        self.assertEqual(result["classification"], "NO_SOURCE")
        self.assertFalse(result["full_day_cadence_certified"])
        self.assertFalse(result["schedule_parity_verified"])
        self.assertFalse(result["clock_compatible"])
        non_source = a504.classify("CANDLE_INTEGRITY", now, (), service_host,
                                   boot_us=10_000_000_000)
        self.assertEqual(non_source["service_duration_state"], "NOT_APPLICABLE")

    def test_a591_systemd_inspection_reads_only_source_service_typed_duration(self):
        base = a504.SOURCE_UNIT
        seen = []
        def runner(args, **kwargs):
            seen.append(args)
            if args[0] == "systemctl":
                active = "active" if args[-1].endswith(".timer") else "activating"
                return subprocess.CompletedProcess(args, 0, (
                    f"LoadState=loaded\nActiveState={active}\nResult=success\n"
                    "DropInPaths=\nNeedDaemonReload=no\nExecMainExitTimestampMonotonic=0\n"), "")
            self.assertEqual(args[0], "busctl")
            if args[-1] == "LastTriggerUSecMonotonic":
                return subprocess.CompletedProcess(args, 0, "t 9990000000\n", "")
            if args[-1] == "WakeSystem":
                return subprocess.CompletedProcess(args, 0, "b false\n", "")
            payload = {
                "ExecMainStartTimestampMonotonic": "t 20000000\n",
                "ExecMainExitTimestampMonotonic": "t 10000000\n",
                "ActiveState": 's "activating"\n',
            }
            return subprocess.CompletedProcess(args, 0, payload[args[-1]], "")
        with patch.object(a504.time, "clock_gettime_ns", return_value=140_000_000_000):
            result = a504.inspect_systemd(base, runner=runner)
        self.assertEqual(result["query"], "READ_ONLY")
        self.assertEqual(result["service_duration_state"], "IN_PROGRESS_GE_120S")
        self.assertEqual([args[-1] for args in seen if args[0] == "busctl"], [
            "LastTriggerUSecMonotonic", "WakeSystem",
            "ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic",
            "ExecMainStartTimestampMonotonic", "ActiveState"])
        self.assertFalse(result["schedule_parity_verified"])
        self.assertFalse(result["clock_compatible"])

    def test_a581_probe_one_source_snapshot_and_sanitized_observational_receipt(self):
        now = art(h=14, minute=36)
        mocked_host = host()
        mocked_host["wake_system_state"] = "FALSE"
        with (patch.object(a504, "_bounded_state_source", return_value="FRESH") as source,
              patch.object(a504, "inspect_systemd", return_value=mocked_host) as systemd,
              patch.object(a504, "journal_invocations", return_value=((), None)) as journal):
            receipt = a504.host_probe(now=now, boot_us=10_000_000_000)
        source.assert_called_once_with(now)
        self.assertEqual(systemd.call_count, len(a504.ROLES))
        self.assertEqual(journal.call_count, len(a504.ROLES))
        self.assertEqual(receipt["boot_coverage"], "FULL_90M")
        self.assertEqual(receipt["roles"][0]["effective_calendar_parity"], "UNKNOWN")
        self.assertEqual(receipt["roles"][0]["wake_system_state"], "FALSE")
        self.assertEqual(a504.sanitize_receipt(json.dumps(receipt).encode()), receipt)
        self.assertNotIn("last_trigger_us", json.dumps(receipt))
        self.assertNotIn("last_public_success_at", json.dumps(receipt))
        self.assertNotIn("2026-11-03T", json.dumps(receipt))

    def test_a581_sanitizer_rejects_buckets_calendar_ttl_and_clock_forgery(self):
        now = art(h=14, minute=36)
        accepted = a504.default_receipt()
        accepted["probe_status"] = "METADATA_ONLY"
        accepted["boot_coverage"] = "FULL_90M"
        for role, _ in a504.ROLES:
            accepted["roles"].append(a504.classify(
                role, now, sample_two(now) if role == "SOURCE_CYCLE" else (), host(),
                boot_us=10_000_000_000,
                source="FRESH" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE"))
        self.assertEqual(a504.sanitize_receipt(json.dumps(accepted).encode()), accepted)
        changes = (
            (None, "boot_coverage", "FULL 90m 2026-11-03"),
            (None, "boot_coverage", 5_400_000_000),
            (0, "expected_slot_buckets_30m", [28, 30, 32]),
            (0, "expected_slot_buckets_30m", [28, 30]),
            (0, "expected_slot_buckets_30m", [True, 30, 31]),
            (0, "matched_slot_buckets_30m", [3, 0, 0]),
            (0, "matched_slot_buckets_30m", [0, 0, 3]),
            (0, "effective_calendar_parity", "MATCH"),
            (0, "effective_calendar_parity", True),
            (0, "wake_system_state", "b true"),
            (0, "wake_system_state", True),
            (0, "service_duration_state", "SILENT_TIMER"),
            (0, "service_duration_state", "NOT_APPLICABLE"),
            (1, "service_duration_state", "GE_120S"),
            (0, "public_ttl_state", "STALE_OR_MISSING"),
            (0, "evidence_ttl_state", "2026-11-03T14:35:00Z"),
            (0, "schedule_parity_verified", True),
            (0, "clock_compatible", True),
        )
        for role_index, key, value in changes:
            with self.subTest(key=key, value=value):
                forged = json.loads(json.dumps(accepted))
                target = forged if role_index is None else forged["roles"][role_index]
                target[key] = value
                self.assertEqual(a504.sanitize_receipt(json.dumps(forged).encode())["roles"], [])
        extra = json.loads(json.dumps(accepted))
        extra["roles"][0]["journal_message"] = "PII-PPI-MARKET"
        self.assertEqual(a504.sanitize_receipt(json.dumps(extra).encode())["roles"], [])

    def test_a570_typed_dbus_timer_property_not_human_systemctl_timespan(self):
        commands = []
        timer = "porota-iol-observation-rc6.timer"
        service = "porota-iol-observation-rc6.service"
        def runner(args, **kwargs):
            commands.append(args)
            if args[0] == "systemctl":
                self.assertNotIn("--property=LastTriggerUSecMonotonic", args)
                self.assertIn(args[-1], (timer, service))
                return subprocess.CompletedProcess(args, 0, (
                    "LoadState=loaded\nActiveState=active\nResult=success\n"
                    "DropInPaths=\nNeedDaemonReload=no\n"), "")
            self.assertEqual(args[:-1], [
                "busctl", "--system", "--no-pager", "get-property",
                "org.freedesktop.systemd1",
                "/org/freedesktop/systemd1/unit/porota_2diol_2dobservation_2drc6_2etimer",
                "org.freedesktop.systemd1.Timer"])
            self.assertEqual(kwargs["timeout"], 3)
            if args[-1] == "LastTriggerUSecMonotonic":
                return subprocess.CompletedProcess(args, 0, "t 9990000000\n", "")
            self.assertEqual(args[-1], "WakeSystem")
            return subprocess.CompletedProcess(args, 0, "b false\n", "")
        receipt = a504.inspect_systemd("porota-iol-observation-rc6", runner=runner)
        self.assertEqual([cmd[0] for cmd in commands], ["systemctl", "systemctl", "busctl", "busctl"])
        self.assertEqual(receipt["query"], "READ_ONLY")
        self.assertEqual(receipt["last_trigger_us"], 9_990_000_000)
        self.assertEqual(receipt["wake_system_state"], "FALSE")
        self.assertEqual(receipt["timer_active"], "active")
        self.assertFalse(receipt["schedule_parity_verified"])
        self.assertFalse(receipt["clock_compatible"])

    def test_a570_dbus_uint64_malformed_values_fail_closed(self):
        base = "porota-candle-integrity-rc6"
        for raw in (
            "", "t 18446744073709551615\n", "t -1\n", "t 01\n",
            "t 1 trailing\n", 's "1"\n', "u 1\n", "t 1\nt 2\n",
            "t 2\r\n", "t 1.0\n", "t 99999999999999999999\n",
            "A" * 65,
        ):
            with self.subTest(raw=raw[:40]):
                def runner(args, **kwargs):
                    self.assertEqual(args[0], "busctl")
                    self.assertEqual(args[-1], "LastTriggerUSecMonotonic")
                    return subprocess.CompletedProcess(args, 0, raw, "")
                self.assertIsNone(a504._typed_timer_last_trigger(base, runner=runner))

    def test_a570_dbus_zero_stays_explicit_zero_not_success(self):
        def runner(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, "t 0\n", "")
        zero = a504._typed_timer_last_trigger("porota-local-eod-history-rc6", runner=runner)
        self.assertEqual(zero, 0)
        self.assertEqual(a504.last_trigger_validation_state(zero, 12345), "ZERO")

    def test_a570_dbus_error_and_bad_unit_never_promote_cadence(self):
        called = []
        def failed(args, **kwargs):
            called.append(args)
            return subprocess.CompletedProcess(args, 1, "", "denied")
        self.assertIsNone(a504._typed_timer_last_trigger(
            "porota-iol-observation-rc6", runner=failed))
        self.assertEqual(len(called), 1)
        self.assertEqual(a504.last_trigger_validation_state(None, 12345), "MISSING_OR_INVALID")
        with self.assertRaises(ValueError):
            a504._typed_timer_last_trigger("not-on-allowlist", runner=failed)
        self.assertEqual(len(called), 1)

    def test_a570_systemd_preflight_rejects_dropin_before_dbus_query(self):
        calls = []
        def runner(args, **kwargs):
            calls.append(args)
            if args[0] == "busctl":
                self.fail("invalid unit state must not reach busctl")
            return subprocess.CompletedProcess(args, 0, (
                "LoadState=loaded\nActiveState=active\nResult=success\n"
                "DropInPaths=/etc/systemd/system/override.conf\nNeedDaemonReload=no\n"), "")
        receipt = a504.inspect_systemd("porota-iol-observation-rc6", runner=runner)
        self.assertEqual(receipt["query"], "UNAVAILABLE")
        self.assertIsNone(receipt["last_trigger_us"])
        self.assertEqual(len(calls), 1)

    def test_journal_query_excludes_message_and_bounds_data(self):
        now = art(h=11, minute=5)
        commands = []
        def runner(args, **kwargs):
            commands.append(args)
            sample = {"__REALTIME_TIMESTAMP": str(int(now.timestamp()*1_000_000)),
                      "_SYSTEMD_UNIT": "porota-iol-observation-rc6.service",
                      "_SYSTEMD_INVOCATION_ID": "a"*32}
            return subprocess.CompletedProcess(args, 0, json.dumps(sample)+"\n", "")
        ticks = a504.journal_invocations("porota-iol-observation-rc6.service", now,
                                         runner=runner)
        self.assertEqual(len(ticks), 1)
        joined = " ".join(commands[0])
        self.assertIn("--output-fields=__REALTIME_TIMESTAMP,_SYSTEMD_UNIT,_SYSTEMD_INVOCATION_ID", joined)
        self.assertNotIn("MESSAGE,", joined)
        self.assertNotIn("--follow", joined)

    def test_a556_journal_metadata_identifies_missing_field_without_reading_message(self):
        now = art(h=11, minute=5)
        unit = "porota-iol-observation-rc6.service"
        outside = art(h=10, minute=20)
        rows = [
            {"__REALTIME_TIMESTAMP": str(int(now.timestamp() * 1_000_000)),
             "_SYSTEMD_UNIT": "other.service", "_SYSTEMD_INVOCATION_ID": "f"*32},
            {"__REALTIME_TIMESTAMP": str(int(now.timestamp() * 1_000_000)),
             "_SYSTEMD_UNIT": unit},
            {"__REALTIME_TIMESTAMP": "invalid", "_SYSTEMD_UNIT": unit,
             "_SYSTEMD_INVOCATION_ID": "a"*32},
            {"__REALTIME_TIMESTAMP": str(int(outside.timestamp() * 1_000_000)),
             "_SYSTEMD_UNIT": unit, "_SYSTEMD_INVOCATION_ID": "b"*32},
        ]
        def runner(args, **kwargs):
            self.assertTrue(any(arg.startswith("--output-fields=") for arg in args))
            self.assertFalse(any("MESSAGE" in arg for arg in args))
            return subprocess.CompletedProcess(
                args, 0, "\n".join(json.dumps(row) for row in rows) + "\n", "")
        invocations, counts = a504.journal_invocations(
            unit, now, runner=runner, with_metadata=True)
        self.assertEqual(counts, {
            "journal_records": 4, "journal_unit_records": 3,
            "journal_invocation_records": 2, "journal_timestamp_records": 1})
        self.assertEqual(invocations, (outside,))  # valid, but outside nominal session slots
        self.assertEqual(a504.journal_metadata_state(invocations, counts, 0),
                         "NO_NOMINAL_SLOT_MATCH")
        self.assertEqual(a504.journal_metadata_state(
            (), dict.fromkeys(a504.JOURNAL_COUNT_FIELDS, 0), 0),
            "NO_JOURNAL_ROWS")
        for counts, reason in (
                ((1, 0, 0, 0), "UNIT_MISSING_OR_MISMATCH"),
                ((1, 1, 0, 0), "INVOCATION_ID_MISSING_OR_INVALID"),
                ((1, 1, 1, 0), "TIMESTAMP_MISSING_OR_INVALID"),
                ((1, 1, 1, 1), "MATCHED_NOMINAL_SLOTS")):
            with self.subTest(reason=reason):
                self.assertEqual(a504.journal_metadata_state(
                    (), dict(zip(a504.JOURNAL_COUNT_FIELDS, counts)),
                    1 if reason == "MATCHED_NOMINAL_SLOTS" else 0), reason)

    def test_a556_absent_or_oversized_journal_has_zero_safe_counts(self):
        unit = "porota-iol-observation-rc6.service"
        for output in ("invalid-json\n", "x" * (a504.MAX_JOURNAL_BYTES + 1)):
            with self.subTest(size=len(output)):
                def runner(args, **kwargs):
                    return subprocess.CompletedProcess(args, 0, output, "")
                invocations, counts = a504.journal_invocations(
                    unit, art(), runner=runner, with_metadata=True)
                self.assertIsNone(invocations)
                self.assertEqual(list(counts.values()), [0, 0, 0, 0])
                self.assertEqual(a504.journal_metadata_state(invocations, counts, 0),
                                 "UNAVAILABLE")

    def test_oversized_journal_fails_closed(self):
        def runner(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, "x"*(a504.MAX_JOURNAL_BYTES+1), "")
        self.assertIsNone(a504.journal_invocations(
            "porota-iol-observation-rc6.service", art(), runner=runner))

    def test_source_real_stage_clocks_are_required_and_compatible_with_a420(self):
        state = self._source_state()
        self.assertEqual(a504.SOURCE_STATE_SCHEMA, a420.STATE_SCHEMA)
        self.assertEqual(tuple(key for key, _ in a504.SOURCE_STAGE_TTLS),
                         ("last_public_success_at", "last_evidence_success_at"))
        self.assertEqual(a504.SOURCE_STAGE_TTLS[0][1], 60)
        self.assertEqual(a504.SOURCE_STAGE_TTLS[1][1], 5 * 60)
        self.assertEqual(self._inspect_source_state(state), "FRESH")
        receipt = a420._state_receipt(json.dumps(state).encode(), art(h=11))
        self.assertEqual(receipt["state_schema"], "MATCHED")
        self.assertEqual(receipt["session"], "TODAY")
        self.assertEqual(receipt["public_last_success"], "WITHIN_5M")
        self.assertEqual(receipt["evidence_last_success"], "WITHIN_5M")
        # No A338 budget sidecar, provider request or Book is read here.
        self.assertEqual(self._inspect_source_state(state, art(h=12)), "BOTH_STALE_OR_MISSING")

    def test_source_old_fabricated_iol_clock_does_not_override_missing_producer_stages(self):
        state = self._source_state(last_public_success_at=None,
                                   last_evidence_success_at=None,
                                   last_iol_success_at="2026-11-03T13:59:59Z")
        self.assertEqual(self._inspect_source_state(state), "BOTH_STALE_OR_MISSING")

    def test_source_each_real_stage_missing_or_expired_fails_closed(self):
        for field, expired_stamp, reason in (
                ("last_public_success_at", "2026-11-03T13:59:00Z", "PUBLIC_STALE_OR_MISSING"),
                ("last_evidence_success_at", "2026-11-03T13:55:00Z", "EVIDENCE_STALE_OR_MISSING")):
            with self.subTest(field=field):
                self.assertEqual(self._inspect_source_state(self._source_state(**{field: None})),
                                 reason)
                self.assertEqual(self._inspect_source_state(self._source_state(**{field: expired_stamp})),
                                 reason)

    def test_both_stage_expirations_have_one_fixed_reason_without_timestamps(self):
        state = self._source_state(last_public_success_at="2026-11-03T13:58:00Z",
                                   last_evidence_success_at="2026-11-03T13:54:00Z")
        reason = self._inspect_source_state(state)
        self.assertEqual(reason, "BOTH_STALE_OR_MISSING")
        self.assertNotIn("2026", reason)
        self.assertNotIn("13:", reason)

    def test_source_rejects_other_session_invalid_or_future_stage_clocks(self):
        self.assertEqual(self._inspect_source_state(self._source_state(session_date="2026-11-02")),
                         "STALE_OR_MISSING")
        for bad_stamp in ("not-a-clock", "2026-11-03T13:59:30", "2026-11-03T14:00:01Z"):
            with self.subTest(bad_stamp=bad_stamp):
                self.assertEqual(self._inspect_source_state(
                    self._source_state(last_public_success_at=bad_stamp)), "UNKNOWN")
        self.assertEqual(self._inspect_source_state(self._source_state(schema="wrong")), "UNKNOWN")

    def test_source_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"state.json"
            path.symlink_to(Path(folder)/"missing")
            with patch.object(a504, "SOURCE_STATE", path):
                self.assertEqual(a504._bounded_state_source(art()), "UNKNOWN")

    def test_sanitizer_rejects_arbitrary_host_fields_and_false_certification(self):
        data = a504.default_receipt()
        data["probe_status"] = "METADATA_ONLY"
        for role,_ in a504.ROLES:
            data["roles"].append({"role":role,"classification":"NO_VERIFICADO",
                                  "nominal_mature_slots":3,"observed_distinct_slots":0,
                                  "last_two_mature_distinct":False,"journal_available":True,
                                  "journal_metadata_state":"NO_JOURNAL_ROWS",
                                  "journal_records":0,"journal_unit_records":0,
                                  "journal_invocation_records":0,"journal_timestamp_records":0,
                                  "last_trigger_validation_state":"VALID",
                                  "expected_slot_buckets_30m":[3,0,0],
                                  "matched_slot_buckets_30m":[0,0,0],
                                  "effective_calendar_parity":"UNKNOWN",
                                  "wake_system_state":"UNKNOWN",
                                  "service_duration_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                                  "public_ttl_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                                  "evidence_ttl_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                                  "schedule_parity_verified":False,"clock_compatible":False,
                                  "source":"UNKNOWN",
                                  "timer":"active","service":"success",
                                  "full_day_cadence_certified":False})
        self.assertEqual(a504.sanitize_receipt(json.dumps(data).encode()),data)
        data["host_secrets"]="must not escape"
        self.assertEqual(a504.sanitize_receipt(json.dumps(data).encode())["roles"],[])
        del data["host_secrets"]
        data["roles"][0]["full_day_cadence_certified"]=True
        self.assertEqual(a504.sanitize_receipt(json.dumps(data).encode())["roles"],[])

    def test_sanitizer_rejects_forged_source_or_schedule_conclusions(self):
        data = a504.default_receipt()
        data["probe_status"] = "METADATA_ONLY"
        for role,_ in a504.ROLES:
            data["roles"].append({"role":role,"classification":"NO_VERIFICADO",
                                  "nominal_mature_slots":3,"observed_distinct_slots":0,
                                  "last_two_mature_distinct":False,"journal_available":True,
                                  "journal_metadata_state":"NO_JOURNAL_ROWS",
                                  "journal_records":0,"journal_unit_records":0,
                                  "journal_invocation_records":0,"journal_timestamp_records":0,
                                  "last_trigger_validation_state":"VALID",
                                  "expected_slot_buckets_30m":[3,0,0],
                                  "matched_slot_buckets_30m":[0,0,0],
                                  "effective_calendar_parity":"UNKNOWN",
                                  "wake_system_state":"UNKNOWN",
                                  "service_duration_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                                  "public_ttl_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                                  "evidence_ttl_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                                  "schedule_parity_verified":False,"clock_compatible":False,
                                  "source":"UNKNOWN",
                                  "timer":"active","service":"success",
                                  "full_day_cadence_certified":False})
        data["roles"][1]["classification"]="NO_SOURCE"
        self.assertEqual(a504.sanitize_receipt(json.dumps(data).encode())["roles"],[])
        data["roles"][1]["classification"]="NO_VERIFICADO"
        data["roles"][0]["classification"]="SCHEDULE_SILENT"
        data["roles"][0]["timer"]="inactive"
        self.assertEqual(a504.sanitize_receipt(json.dumps(data).encode())["roles"],[])

    def test_a556_sanitizer_rejects_forged_counts_and_optimistic_metadata(self):
        data = a504.default_receipt()
        data["probe_status"] = "METADATA_ONLY"
        for role, _ in a504.ROLES:
            data["roles"].append({
                "role":role, "classification":"NO_VERIFICADO",
                "nominal_mature_slots":3, "observed_distinct_slots":0,
                "last_two_mature_distinct":False, "journal_available":True,
                "journal_metadata_state":"NO_NOMINAL_SLOT_MATCH",
                "journal_records":4, "journal_unit_records":3,
                "journal_invocation_records":2, "journal_timestamp_records":1,
                "last_trigger_validation_state":"VALID",
                "expected_slot_buckets_30m":[3,0,0],
                "matched_slot_buckets_30m":[0,0,0],
                "effective_calendar_parity":"UNKNOWN",
                "wake_system_state":"UNKNOWN",
                "service_duration_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                "public_ttl_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                "evidence_ttl_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                "schedule_parity_verified":False, "clock_compatible":False,
                "source":"UNKNOWN", "timer":"active", "service":"success",
                "full_day_cadence_certified":False})
        self.assertEqual(a504.sanitize_receipt(json.dumps(data).encode()), data)
        for key, bad in (
                ("journal_records", 1500),
                ("journal_unit_records", 9),
                ("journal_timestamp_records", 9),
                ("journal_metadata_state", "MATCHED_NOMINAL_SLOTS"),
                ("observed_distinct_slots", 2),
                ("journal_records", True),
                ("journal_metadata_state", "UNTRUSTED_READER_SECRET")):
            with self.subTest(key=key,bad=bad):
                forged = json.loads(json.dumps(data))
                forged["roles"][0][key] = bad
                self.assertEqual(
                    a504.sanitize_receipt(json.dumps(forged).encode())["roles"], [])
        pending = json.loads(json.dumps(data))
        pending["roles"][0]["journal_metadata_state"] = "MATCHING_NOT_EVALUATED"
        self.assertEqual(a504.sanitize_receipt(json.dumps(pending).encode()), pending)
        pending["roles"][0]["classification"] = "RECENT_INVOCATIONS_OBSERVED"
        self.assertEqual(a504.sanitize_receipt(json.dumps(pending).encode())["roles"], [])

    def test_a559_sanitizer_rejects_raw_monotonic_fields_and_false_trigger_states(self):
        raw = a504.default_receipt()
        raw["probe_status"] = "METADATA_ONLY"
        for role, _ in a504.ROLES:
            raw["roles"].append({
                "role":role, "classification":"NO_VERIFICADO",
                "nominal_mature_slots":3, "observed_distinct_slots":0,
                "last_two_mature_distinct":False, "journal_available":True,
                "last_trigger_validation_state":"ZERO",
                "journal_metadata_state":"MATCHING_NOT_EVALUATED",
                "journal_records":290, "journal_unit_records":58,
                "journal_invocation_records":58, "journal_timestamp_records":58,
                "expected_slot_buckets_30m":[3,0,0],
                "matched_slot_buckets_30m":[0,0,0],
                "effective_calendar_parity":"UNKNOWN",
                "wake_system_state":"UNKNOWN",
                "service_duration_state":"UNKNOWN" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                "public_ttl_state":"STALE_OR_MISSING" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                "evidence_ttl_state":"FRESH" if role == "SOURCE_CYCLE" else "NOT_APPLICABLE",
                "schedule_parity_verified":False, "clock_compatible":False,
                "source":"PUBLIC_STALE_OR_MISSING", "timer":"active",
                "service":"success", "full_day_cadence_certified":False})
        self.assertEqual(a504.sanitize_receipt(json.dumps(raw).encode()), raw)
        for bad in (123, True, "2026-11-03T14:36:00", "SECRET", "VALIDATE_ME", None):
            with self.subTest(bad=bad):
                forged = json.loads(json.dumps(raw))
                forged["roles"][0]["last_trigger_validation_state"] = bad
                self.assertEqual(a504.sanitize_receipt(json.dumps(forged).encode())["roles"], [])
        for extra in ("last_trigger_us", "boot_us", "message", "service_timestamp"):
            with self.subTest(extra=extra):
                forged = json.loads(json.dumps(raw))
                forged["roles"][0][extra] = 123456789
                self.assertEqual(a504.sanitize_receipt(json.dumps(forged).encode())["roles"], [])
        for changed in (("observed_distinct_slots", 1),
                        ("classification", "RECENT_INVOCATIONS_OBSERVED"),
                        ("last_two_mature_distinct", True)):
            with self.subTest(changed=changed):
                forged = json.loads(json.dumps(raw))
                key, val = changed
                forged["roles"][0][key] = val
                self.assertEqual(a504.sanitize_receipt(json.dumps(forged).encode())["roles"], [])

    def test_workflow_uses_existing_nonrecurring_host_job_and_pr_is_offhost(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("rc6_a504_systemd_cadence_ro.py", text)
        self.assertIn("github.event_name != 'pull_request'", text)
        self.assertNotIn("  schedule:", text)
        self.assertNotIn("PPI Watch", text)

    def test_failing_sanitizer_executes_exact_raw_cleanup_without_touching_other_artifacts(self):
        """Execute the workflow shell itself with mocked SSH and sanitizer only."""
        workflow = WORKFLOW.read_text(encoding="utf-8")
        body = workflow.split("      - name: A504 bounded systemd cadence metadata (no journal messages)\n", 1)[1]
        body = body.split("      - name: A504 publish only sanitized bounded cadence classifications\n", 1)[0]
        shell = textwrap.dedent(body.split("        run: |\n", 1)[1])
        self.assertIn("trap 'rm -f -- evidence/.a504-raw.json' EXIT", shell)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "evidence").mkdir()
            (root / "scripts").mkdir()
            (root / "bin").mkdir()
            (root / "scripts/rc6_a504_systemd_cadence_ro.py").write_text("# mock stdin\n")
            (root / "evidence/.a504-raw.json").write_text("old untrusted stdout")
            other = root / "evidence/.raw.json"
            other.write_text("A420 raw artifact untouched")
            receipt = root / "evidence/a504-cadence.json"
            receipt.write_text("validated receipt untouched")
            ssh_mock = root / "bin/ssh"
            ssh_mock.write_text("#!/bin/sh\nprintf 'untrusted simulated stdout\\n'\n")
            ssh_mock.chmod(0o700)
            sanitizer_mock = root / "bin/python3"
            sanitizer_mock.write_text("#!/bin/sh\nexit 49 # force sanitizer failure before its output\n")
            sanitizer_mock.chmod(0o700)
            env = dict(os.environ)
            env.update({"PATH": str(root / "bin") + os.pathsep + env.get("PATH", ""),
                        "DO_USER": "mock-user", "DO_HOST": "mock-host"})
            completed = subprocess.run(["bash", "-c", shell], cwd=root, env=env,
                                       capture_output=True, text=True, timeout=5, check=False)
            self.assertEqual(completed.returncode, 49, completed.stderr)
            self.assertFalse((root / "evidence/.a504-raw.json").exists())
            self.assertEqual(other.read_text(), "A420 raw artifact untouched")
            self.assertEqual(receipt.read_text(), "validated receipt untouched")


if __name__ == "__main__":
    unittest.main()
