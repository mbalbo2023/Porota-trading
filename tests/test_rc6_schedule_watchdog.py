"""A358 deterministic tests; no GitHub network and no broker calls."""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import rc6_schedule_watchdog as a358


def at(hour, minute):
    return datetime(2026, 11, 2, hour + 3, minute, tzinfo=timezone.utc)


def run(hour, minute, **kw):
    value = dict(id=hour * 100 + minute, event="schedule", run_attempt=1, head_branch="main",
                 status="completed", created_at=at(hour, minute).isoformat())
    value.update(kw)
    return value


class ScheduleWatchdogTest(unittest.TestCase):
    def setUp(self):
        # Cadence fixtures control their observation day independently of a checkout.
        calendar = patch.object(a358, "observation_day", return_value="REGULAR")
        self.calendar_day = calendar.start()
        self.addCleanup(calendar.stop)

    def test_observation_days_preserve_t1_and_suppress_holiday_or_unverified_alerts(self):
        cases = [
            ("2026-12-07T21:29:00Z", "LIMITED_T1_SOURCE_ONLY", 46, "P1_SCHEDULE_SILENT"),
            ("2026-12-08T21:29:00Z", "CLOSED", 0, "NOT_APPLICABLE_CLOSED"),
            ("2027-01-04T21:29:00Z", "NO_VERIFICADO", 0, "NO_VERIFICADO"),
            ("2026-10-30T21:29:00Z", "REGULAR", 40, "P1_SCHEDULE_SILENT"),
        ]
        for instant, day_status, expected_slots, status in cases:
            with self.subTest(instant=instant):
                self.calendar_day.return_value = day_status
                now = datetime.fromisoformat(instant)
                self.assertEqual(expected_slots, len(a358.slots(now.astimezone(a358.ART).date())))
                result = a358.classify([], now, workflow_state="active")
                self.assertEqual(day_status, result["observation_day"])
                self.assertEqual(status, result["status"])
                if day_status == "NO_VERIFICADO":
                    self.assertEqual("OBSERVATION_CALENDAR_UNVERIFIED", result["reason"])

    def test_expected_10_37_and_18_07(self):
        slots = a358.slots(at(10, 40).astimezone(a358.ART).date())
        self.assertEqual("10:37", slots[0].astimezone(a358.ART).strftime("%H:%M"))
        self.assertEqual("18:07", slots[-1].astimezone(a358.ART).strftime("%H:%M"))

    def test_off_host_window_arrival_before_final_declared_cron_is_not_proven_late(self):
        run = dict(id=1, event="schedule", run_attempt=1, head_branch="main",
                   created_at="2026-10-30T20:47:00Z")  # 17:47 ART
        now = datetime.fromisoformat("2026-10-30T21:30:00Z")
        result = a358.classify([run], now, workflow_state="active")
        self.assertEqual(40, result["mature_expected_slots"])
        self.assertEqual(1, result["off_session_runs"])
        self.assertEqual(0, result["after_last_declared_slot_count"])
        self.assertEqual(0, result["latest_creation_after_last_slot_lower_bound_seconds"])

    def test_weekend_closed_is_explicit(self):
        d = datetime(2026, 11, 1, 16, tzinfo=timezone.utc)
        self.assertEqual("NOT_APPLICABLE_CLOSED", a358.classify([], d)["status"])

    def test_two_mature_slots_silent(self):
        self.assertEqual("P1_SCHEDULE_SILENT", a358.classify([], at(11, 4))["status"])

    def test_not_premature_before_two_mature(self):
        self.assertEqual("NO_VERIFICADO", a358.classify([], at(10, 52))["status"])

    def test_manual_push_retry_do_not_count(self):
        noise = [run(10, 37, event="workflow_dispatch"), run(10, 47, event="push"),
                 run(10, 57, run_attempt=2)]
        result = a358.classify(noise, at(11, 12))
        self.assertEqual(0, result["genuine_runs_today"])
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])

    def test_genuine_recent_first_attempts(self):
        result = a358.classify([run(10, 37), run(10, 47), run(10, 57)], at(11, 4))
        self.assertEqual("RECENT_SCHEDULE_OBSERVED", result["status"])

    def test_run_from_other_day_not_counted(self):
        older = run(10, 37, created_at="2026-10-30T13:37:00Z")
        self.assertEqual(0, a358.classify([older], at(11, 5))["genuine_runs_today"])

    def test_workflow_disabled_is_p1(self):
        result = a358.classify([], at(10, 39), workflow_state="disabled_manually")
        self.assertEqual("P1_WORKFLOW_DISABLED", result["status"])

    def test_no_false_causal_proof_from_partial_runs(self):
        result = a358.classify([run(10, 37)], at(11, 15))
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
        self.assertEqual(1, result["genuine_runs_today"])

    def test_real_monday_late_20_12_does_not_erase_46_mature_slots(self):
        """Actual #41543540643 was a genuine but off-session event."""
        late = dict(id=41543540643, event="schedule", run_attempt=1,
                    head_branch="main", created_at="2026-11-02T23:12:06Z")
        now = datetime(2026, 11, 3, 2, 13, tzinfo=timezone.utc)
        result = a358.classify([late], now, workflow_state="active")
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
        self.assertEqual("TWO_MATURE_SLOTS_WITHOUT_RUN", result["reason"])
        self.assertEqual("MATURE_RUN_COUNT_LOWER_BOUND", result["detection_basis"])
        self.assertEqual(46, result["mature_expected_slots"])
        self.assertEqual(1, result["genuine_runs_today"])
        self.assertEqual(0, result["genuine_in_session"])
        self.assertEqual(1, result["off_session_runs"])
        self.assertEqual(45, result["missing_mature_run_lower_bound"])
        self.assertEqual(0, result["overdue_slots_after_last_run"])
        self.assertEqual(1, result["after_last_declared_slot_count"])
        self.assertEqual(7506, result["latest_creation_after_last_slot_lower_bound_seconds"])
        self.assertTrue(result["multi_hour_delayed_creation_proven"])
        self.assertEqual("NO_VERIFICADO", result["market_watch_runtime_recovered"])

    def test_nov11_sanitized_p1_46_slots_two_runs_44_missing(self):
        """A358 receipt counts; first in-session timestamp is a synthetic stand-in."""
        created = [
            dict(id=43100000001, event="schedule", run_attempt=1,
                 head_branch="main", created_at="2026-11-11T13:37:03Z"),
            dict(id=43100000002, event="schedule", run_attempt=1,
                 head_branch="main", created_at="2026-11-12T01:55:04Z"),
        ]
        observed = datetime(2026, 11, 12, 1, 58, 59, tzinfo=timezone.utc)
        result = a358.classify(created, observed, workflow_state="active",
                               api_day_covered=True)
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
        self.assertEqual("TWO_MATURE_SLOTS_WITHOUT_RUN", result["reason"])
        self.assertEqual("MATURE_RUN_COUNT_LOWER_BOUND", result["detection_basis"])
        self.assertEqual(46, result["mature_expected_slots"])
        self.assertEqual(2, result["genuine_runs_today"])
        self.assertEqual(1, result["genuine_in_session"])
        self.assertEqual(1, result["off_session_runs"])
        self.assertEqual(44, result["missing_mature_run_lower_bound"])
        self.assertFalse(result["latest_two_mature_slots_compatible"])
        self.assertEqual(17284, result["latest_creation_after_last_slot_lower_bound_seconds"])
        self.assertEqual("NO_VERIFICADO", result["market_watch_runtime_recovered"])

    def test_both_actual_nov02_delayed_schedule_events_remain_p1(self):
        """Actual GitHub created_at, not a synthetic provider delay claim."""
        created = [
            dict(id=41543540643, event="schedule", run_attempt=1,
                 head_branch="main", created_at="2026-11-02T23:12:06Z"),
            dict(id=41568900395, event="schedule", run_attempt=1,
                 head_branch="main", created_at="2026-11-03T02:53:48Z"),
        ]
        result = a358.classify(created, datetime(2026, 11, 3, 2, 56,
                                                 tzinfo=timezone.utc),
                               workflow_state="active")
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
        self.assertEqual("MATURE_RUN_COUNT_LOWER_BOUND", result["detection_basis"])
        self.assertEqual(46, result["mature_expected_slots"])
        self.assertEqual(2, result["genuine_runs_today"])
        self.assertEqual(0, result["genuine_in_session"])
        self.assertEqual(2, result["off_session_runs"])
        self.assertEqual(44, result["missing_mature_run_lower_bound"])
        self.assertEqual(2, result["after_last_declared_slot_count"])
        self.assertEqual(20808, result["latest_creation_after_last_slot_lower_bound_seconds"])
        self.assertTrue(result["multi_hour_delayed_creation_proven"])
        self.assertEqual("NO_VERIFICADO", result["market_watch_runtime_recovered"])

    def test_early_or_after_host_gate_runs_never_count_as_in_session_recovery(self):
        early = a358.classify([run(10, 7), run(10, 17)], at(10, 45))
        self.assertEqual("NO_VERIFICADO", early["status"])
        self.assertEqual("INSUFFICIENT_IN_SESSION_SCHEDULE_EVIDENCE", early["reason"])
        self.assertEqual(0, early["genuine_in_session"])
        self.assertEqual(2, early["off_session_runs"])

        # Market Watch stops at 18:15. The 18:07 cron's 12m grace does
        # NOT authorize host evidence from a genuine run created at 18:16.
        too_late_for_host = a358.classify([run(18, 16)], at(18, 17))
        self.assertEqual(0, too_late_for_host["genuine_in_session"])
        self.assertEqual(1, too_late_for_host["off_session_runs"])
        self.assertEqual(540, too_late_for_host[
            "latest_creation_after_last_slot_lower_bound_seconds"])
        self.assertFalse(too_late_for_host["multi_hour_delayed_creation_proven"])

    def test_host_time_gate_matches_existing_bounded_t1_extension(self):
        for day, expected in (
            ("2026-10-30", "17:15"),
            ("2026-11-02", "18:15"),
            ("2026-12-31", "18:15"),
            ("2027-01-01", "17:15"),
        ):
            with self.subTest(day=day):
                value = datetime.fromisoformat(day).date()
                self.assertEqual(expected, a358.host_window_close(value)
                                 .astimezone(a358.ART).strftime("%H:%M"))

    def test_two_healthy_in_session_runs_do_not_create_false_p1(self):
        result = a358.classify([run(10, 37), run(10, 47)], at(11, 4))
        self.assertEqual("RECENT_SCHEDULE_OBSERVED", result["status"])
        self.assertEqual(2, result["mature_expected_slots"])
        self.assertEqual(2, result["genuine_in_session"])
        self.assertEqual(0, result["missing_mature_run_lower_bound"])
        self.assertEqual(0, result["off_session_runs"])
        self.assertEqual(2, result["distinct_mature_slot_compatible_count"])
        self.assertTrue(result["latest_two_mature_slots_compatible"])

    def test_two_early_same_slot_runs_cannot_claim_schedule_cadence(self):
        # A reviewer found the pre-A499 false GREEN: at 10:55 ART, one
        # nominal slot is mature, but runs at 10:38/10:39 used to claim two.
        result = a358.classify([run(10, 38), run(10, 39)], at(10, 55))
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual(1, result["mature_expected_slots"])
        self.assertEqual(2, result["genuine_in_session"])
        self.assertEqual(1, result["distinct_mature_slot_compatible_count"])
        self.assertFalse(result["latest_two_mature_slots_compatible"])

    def test_two_burst_runs_near_second_slot_cannot_claim_schedule_cadence(self):
        # At 11:00 ART, 10:37/10:47 are both mature. These two one-minute-
        # apart runs are compatible with 10:47 only, NOT two distinct slots.
        for sample in ((run(10, 47), run(10, 48)),
                       (run(10, 46), run(10, 47))):
            with self.subTest(sample=sample):
                result = a358.classify(list(sample), at(11, 0))
                self.assertEqual("NO_VERIFICADO", result["status"])
                self.assertEqual("DISTINCT_MATURE_SLOT_EVIDENCE_INSUFFICIENT",
                                 result["reason"])
                self.assertEqual(2, result["mature_expected_slots"])
                self.assertEqual(1, result["distinct_mature_slot_compatible_count"])
                self.assertFalse(result["latest_two_mature_slots_compatible"])

    def test_two_separate_slot_compatible_arrivals_are_observed(self):
        result = a358.classify([run(10, 38), run(10, 48)], at(11, 4))
        self.assertEqual("RECENT_SCHEDULE_OBSERVED", result["status"])
        self.assertEqual(2, result["distinct_mature_slot_compatible_count"])
        self.assertTrue(result["latest_two_mature_slots_compatible"])

    def test_second_slot_does_not_accept_creation_after_half_cadence(self):
        late_first = run(10, 42, created_at=at(10, 42).replace(second=1).isoformat())
        result = a358.classify([late_first, run(10, 48)], at(11, 4))
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual(1, result["distinct_mature_slot_compatible_count"])

    def test_last_two_mature_slots_must_be_consecutive_and_both_compatible(self):
        # 10:57 is missing, though last pair of raw created_at events was
        # separated by exactly 20 min and would pass the old gaps[-1] gate.
        result = a358.classify([run(10, 38), run(10, 48), run(11, 8)], at(11, 24))
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual(4, result["mature_expected_slots"])
        self.assertEqual(3, result["distinct_mature_slot_compatible_count"])
        self.assertFalse(result["latest_two_mature_slots_compatible"])

    def test_late_prior_art_day_receipt_cannot_masquerade_as_today_cadence(self):
        # 02-Nov 23:53 ART is 03-Nov 02:53 UTC, but still belongs to
        # previous ART day: even paired with Tue 10:48 it must not be fresh.
        old = run(10, 38, id=41568900395,
                  created_at="2026-11-03T02:53:48Z")
        fresh = run(10, 48, id=42222333,
                    created_at="2026-11-03T13:48:00Z")
        now = datetime(2026, 11, 3, 14, 4, tzinfo=timezone.utc)
        result = a358.classify([old, fresh], now)
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual(1, result["genuine_runs_today"])
        self.assertEqual(1, result["distinct_mature_slot_compatible_count"])
        self.assertFalse(result["latest_two_mature_slots_compatible"])

    def test_two_missed_mature_slots_cannot_be_reset_by_late_run(self):
        result = a358.classify([run(10, 37), run(10, 47),
                                 run(20, 12)], datetime(2026, 11, 3, 2, 13,
                                                       tzinfo=timezone.utc))
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
        self.assertEqual(46 - 3, result["missing_mature_run_lower_bound"])
        self.assertEqual(1, result["off_session_runs"])

    def test_all_genuine_runs_outside_business_window_still_p1(self):
        # Native schedules can fire before the 10:37 useful window and long
        # after 18:07. They remain real events but not evidence of 46 slots.
        samples = [run(10, 7), run(10, 17), run(10, 27), run(20, 12)]
        now = datetime(2026, 11, 3, 2, 13, tzinfo=timezone.utc)
        result = a358.classify(samples, now)
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
        self.assertEqual("TWO_MATURE_SLOTS_WITHOUT_RUN", result["reason"])
        self.assertEqual("MATURE_RUN_COUNT_LOWER_BOUND", result["detection_basis"])
        self.assertEqual(0, result["genuine_in_session"])
        self.assertEqual(4, result["off_session_runs"])
        self.assertEqual(42, result["missing_mature_run_lower_bound"])

    def test_same_run_id_does_not_double_count_and_conflict_fails_closed(self):
        first = run(10, 37, id=11001)
        duplicate = dict(first)
        result = a358.classify([first, duplicate], at(11, 15))
        self.assertEqual(1, result["genuine_runs_today"])
        self.assertEqual(2, result["missing_mature_run_lower_bound"])
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])

        conflicting = run(10, 47, id=11001)
        result = a358.classify([first, conflicting], at(11, 15))
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual("GENUINE_RUN_ID_CONFLICT", result["reason"])

    def test_genuine_run_missing_id_fails_closed(self):
        candidate = run(10, 37)
        candidate.pop("id")
        result = a358.classify([candidate], at(11, 15))
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual("GENUINE_RUN_ID_MISSING_OR_INVALID", result["reason"])

    def test_api_first_page_completeness_is_explicit(self):
        now = datetime(2026, 11, 3, 2, 13, tzinfo=timezone.utc)
        old = run(10, 37, created_at="2026-10-30T13:37:00Z")
        fresh = run(20, 12, created_at="2026-11-02T23:12:06Z")
        self.assertTrue(a358.api_page_covers_art_day([fresh, old], now))
        full_day = [dict(fresh, id=i + 1) for i in range(100)]
        self.assertFalse(a358.api_page_covers_art_day(full_day, now))
        self.assertTrue(a358.api_page_covers_art_day(full_day[:-1] + [old], now))
        self.assertFalse(a358.api_page_covers_art_day([old, fresh], now))
        self.assertFalse(a358.api_page_covers_art_day([dict(fresh, created_at="bad")], now))

        inconclusive = a358.classify([fresh], now, api_day_covered=False)
        self.assertEqual("NO_VERIFICADO", inconclusive["status"])
        self.assertEqual("SCHEDULE_API_DAY_INCOMPLETE", inconclusive["reason"])
        self.assertEqual(45, inconclusive["missing_mature_run_lower_bound"])

    def test_bad_datetime_fails_closed(self):
        self.assertIsNone(a358.parse_clock("2026-11-02T12:01:00"))
        with self.assertRaises(ValueError):
            a358.classify([], datetime(2026, 11, 2, 12))

    def test_dedupe_existing_marker(self):
        receipt = {"date_art": "2026-11-02", "status": "P1_SCHEDULE_SILENT"}
        marker = "<!--RC6-A358:2026-11-02:P1_SCHEDULE_SILENT-->"
        sent = []
        state = a358.dedupe_issue("P1_SCHEDULE_SILENT", receipt, "mock_token",
                get=lambda *_: [{"body": marker}], post=lambda *a: sent.append(a))
        self.assertEqual("ALREADY_REPORTED", state)
        self.assertEqual([], sent)

    def test_dedupe_many_small_pages_recognizes_existing_marker(self):
        """The legacy #732 volume overflows one 100-comment response."""
        receipt = {"date_art": "2026-11-02", "status": "P1_SCHEDULE_SILENT"}
        marker = "<!--RC6-A358:2026-11-02:P1_SCHEDULE_SILENT-->"
        pages = []

        def get(url, _token):
            pages.append(url)
            self.assertIn("since=2026-11-02T03:00:00Z", url)
            self.assertIn("per_page=5", url)
            page = int(url.rsplit("page=", 1)[1])
            if page < 19:
                return [{"body": "sanitized fixture " + str(i)} for i in range(5)]
            return [{"body": marker}]

        result = a358.dedupe_issue("P1_SCHEDULE_SILENT", receipt, "mock",
                                   get=get, post=lambda *_: self.fail("duplicate"))
        self.assertEqual("ALREADY_REPORTED", result)
        self.assertEqual(19, len(pages))

    def test_dedupe_posts_once_only_after_complete_scan(self):
        receipt = {"date_art": "2026-11-02", "status": "P1_SCHEDULE_SILENT",
                   "observed_at_utc": "2026-11-02T23:11:54Z",
                   "workflow_state": "active", "genuine_runs_today": 0,
                   "overdue_slots_after_last_run": 2}
        pages, posted = [], []

        def get(url, _token):
            pages.append(int(url.rsplit("page=", 1)[1]))
            return ([{"body": "fixture"}] * 5) if len(pages) < 3 else []

        def post(url, data, _token):
            posted.append((url, data))
            return 201

        result = a358.dedupe_issue("P1_SCHEDULE_SILENT", receipt, "mock",
                                   get=get, post=post)
        self.assertEqual("ISSUE_COMMENT_CREATED", result)
        self.assertEqual([1, 2, 3], pages)
        self.assertEqual(1, len(posted))
        self.assertIn("<!--RC6-A358:2026-11-02:P1_SCHEDULE_SILENT-->",
                      posted[0][1]["body"])

    def test_dedupe_uses_issue1093_for_both_read_and_one_post(self):
        """A closed legacy comment destination must not swallow the P1 alert."""
        receipt = {"date_art": "2026-11-11", "status": "P1_SCHEDULE_SILENT",
                   "observed_at_utc": "2026-11-12T01:58:59Z",
                   "workflow_state": "active", "genuine_runs_today": 2,
                   "overdue_slots_after_last_run": 0}
        fetched, posted = [], []

        def get(url, _token):
            fetched.append(url)
            return []

        def post(url, data, _token):
            posted.append((url, data))
            return 201

        self.assertEqual("ISSUE_COMMENT_CREATED",
                         a358.dedupe_issue("P1_SCHEDULE_SILENT", receipt, "mock",
                                           get=get, post=post))
        self.assertEqual(1, len(fetched))
        self.assertEqual(1, len(posted))
        expected = "https://api.github.com/repos/mbalbo2023/Porota-trading/issues/1093/comments"
        self.assertTrue(fetched[0].startswith(expected + "?since=2026-11-11T03:00:00Z"))
        self.assertEqual(expected, posted[0][0])
        self.assertIn("<!--RC6-A358:2026-11-11:P1_SCHEDULE_SILENT-->",
                      posted[0][1]["body"])

    def test_december_fourth_comment_explains_the_actual_p1_predicate(self):
        arrivals = [(47300658547, "2026-12-04T08:47:49Z"),
                    (47317701438, "2026-12-04T10:37:39Z"),
                    (47428783488, "2026-12-04T21:27:24Z")]
        runs = [dict(id=run_id, created_at=stamp, head_branch="main",
                     event="schedule", run_attempt=1) for run_id, stamp in arrivals]
        receipt = a358.classify(runs, datetime.fromisoformat("2026-12-04T21:29:05.378448Z"),
                                workflow_state="active")
        self.assertEqual("P1_SCHEDULE_SILENT", receipt["status"])
        post = Mock(return_value=201)
        self.assertEqual("ISSUE_COMMENT_CREATED", a358.dedupe_issue(
            receipt["status"], receipt, "mock", get=lambda *_: [], post=post))
        body = post.call_args.args[1]["body"]
        for field in ("MATURE_RUN_COUNT_LOWER_BOUND", "intervalos maduros `46`",
                      "corridas genuinas `3`", "en franja `0`",
                      "faltantes por conteo (mínimo) `43`",
                      "intervalos maduros sin corrida posterior `0`", "gracia `12 min`"):
            self.assertIn(field, body)

    def test_disabled_workflow_notification_does_not_claim_a_measured_cadence(self):
        receipt = a358.classify([], at(12, 0), workflow_state="disabled_manually")
        post = Mock(return_value=201)
        self.assertEqual("ISSUE_COMMENT_CREATED", a358.dedupe_issue(
            receipt["status"], receipt, "mock", get=lambda *_: [], post=post))
        body = post.call_args.args[1]["body"]
        self.assertIn("WORKFLOW_NOT_ACTIVE", body)
        self.assertNotIn("- corridas genuinas", body)
        self.assertNotIn("faltantes por conteo", body)

    def test_no_notification_for_non_p1(self):
        self.assertEqual("NOT_REQUIRED", a358.dedupe_issue("NO_VERIFICADO", {}, "mock"))

    def test_dedupe_fails_if_unbounded(self):
        receipt = {"date_art": "2026-11-02"}
        with self.assertRaisesRegex(ValueError, "A358_UNBOUNDED_DEDUPE"):
            a358.dedupe_issue("P1_SCHEDULE_SILENT", receipt, "mock",
                              get=lambda *_: [{"body": "x"}] * a358.DEDUPE_PAGE_SIZE,
                              post=lambda *_: self.fail("must not post"))

    def test_dedupe_incomplete_api_scan_never_posts(self):
        calls = []

        def get(_url, _token):
            calls.append(1)
            if len(calls) == 2:
                raise ValueError("A358_API_RESPONSE_TOO_LARGE")
            return [{"body": "fixture"}] * a358.DEDUPE_PAGE_SIZE

        with self.assertRaisesRegex(ValueError, "A358_API_RESPONSE_TOO_LARGE"):
            a358.dedupe_issue("P1_SCHEDULE_SILENT", {"date_art": "2026-11-02"}, "mock",
                              get=get, post=lambda *_: self.fail("must not post"))

    def test_dedupe_malformed_page_and_art_date_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "A358_DATE_ART_INVALID"):
            a358.dedupe_issue("P1_SCHEDULE_SILENT", {"date_art": "2026-11-02T00:00:00Z"},
                              "mock", get=lambda *_: self.fail("bad date not queried"))
        with self.assertRaisesRegex(ValueError, "A358_COMMENTS_SHAPE_INVALID"):
            a358.dedupe_issue("P1_SCHEDULE_SILENT", {"date_art": "2026-11-02"},
                              "mock", get=lambda *_: [{"metadata": "body missing"}],
                              post=lambda *_: self.fail("must not post"))

    def test_notification_error_class_is_sanitized_preserves_p1_reason(self):
        p1 = {"schema": "rc6.a358.schedule-watch.v1", "status": "P1_SCHEDULE_SILENT",
              "reason": "TWO_MATURE_SLOTS_WITHOUT_RUN", "date_art": "2026-11-02"}
        with tempfile.TemporaryDirectory() as tmp:
            target = str(Path(tmp) / "receipt.json")
            with patch.dict(os.environ, {"GH_TOKEN": "mock_token_123456"}):
                with patch.object(a358, "_get", side_effect=[
                    {"state": "active"}, {"workflow_runs": []}]):
                    with patch.object(a358, "classify", return_value=p1):
                        with patch.object(a358, "dedupe_issue", side_effect=
                                          a358.A358SafeError("A358_API_RESPONSE_TOO_LARGE")):
                            code = a358.main(["--output", target, "--notify"])
            self.assertEqual(3, code)
            result = json.loads(Path(target).read_text(encoding="utf-8"))
            self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
            self.assertEqual("TWO_MATURE_SLOTS_WITHOUT_RUN", result["reason"])
            self.assertEqual("NO_VERIFICADO", result["notification"])
            self.assertEqual("A358_API_RESPONSE_TOO_LARGE",
                             result["notification_error_class"])
            self.assertNotIn("mock_token_123456", json.dumps(result))

    def test_issue1093_post_http403_preserves_p1_and_sanitizes_error(self):
        """The notification's HTTP failure must not erase scheduler evidence."""
        p1 = {"schema": "rc6.a358.schedule-watch.v1", "status": "P1_SCHEDULE_SILENT",
              "reason": "TWO_MATURE_SLOTS_WITHOUT_RUN", "date_art": "2026-11-11",
              "observed_at_utc": "2026-11-12T01:58:59Z", "workflow_state": "active",
              "genuine_runs_today": 2, "overdue_slots_after_last_run": 0}
        requests, scanned = [], []

        def forbidden(url, _data, _token):
            requests.append(url)
            raise HTTPError(url, 403, "private status/body", None, None)

        def empty_comments(url, _token):
            scanned.append(url)
            return []

        # The helper binds its HTTP defaults at definition time. Inject both
        # functions explicitly so the complete dedupe+notification path is
        # exercised without ever reaching GitHub.
        original_dedupe = a358.dedupe_issue

        def mocked_transport(status, receipt, token):
            return original_dedupe(status, receipt, token,
                                   get=empty_comments, post=forbidden)

        with tempfile.TemporaryDirectory() as tmp:
            target = str(Path(tmp) / "receipt.json")
            with patch.dict(os.environ, {"GH_TOKEN": "private_mock_token_123"}):
                with patch.object(a358, "_get", side_effect=[
                    {"state": "active"}, {"total_count": 0, "workflow_runs": []}]):
                    with patch.object(a358, "classify", return_value=p1):
                        with patch.object(a358, "dedupe_issue", side_effect=mocked_transport):
                            code = a358.main(["--output", target, "--notify"])
            result = json.loads(Path(target).read_text(encoding="utf-8"))
        self.assertEqual(3, code)
        self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
        self.assertEqual("TWO_MATURE_SLOTS_WITHOUT_RUN", result["reason"])
        self.assertEqual("A358_HTTP_ERROR", result["notification_error_class"])
        self.assertEqual("NO_VERIFICADO", result["notification"])
        expected = "https://api.github.com/repos/mbalbo2023/Porota-trading/issues/1093/comments"
        self.assertEqual([expected], requests)
        self.assertEqual(1, len(scanned))
        self.assertTrue(scanned[0].startswith(expected + "?"))
        self.assertNotIn("private_mock_token_123", json.dumps(result))
        self.assertNotIn("private status/body", json.dumps(result))

    def test_issue_comment_get_http403_never_attempts_post(self):
        """Incomplete deduplication must not post into an unknown state."""
        failed_get = HTTPError("https://api.github.com", 403, "private", None, None)
        with self.assertRaises(HTTPError):
            a358.dedupe_issue("P1_SCHEDULE_SILENT", {"date_art": "2026-11-11"},
                              "mock", get=lambda *_: (_ for _ in ()).throw(failed_get),
                              post=lambda *_: self.fail("must not post"))

    def _run_cli_at(self, now, rows, *, workflow_state="active", payload=None,
                    notification=False):
        """Exercise the real CLI/classifier with a bounded synthetic REST response."""
        if payload is None:
            payload = {"total_count": len(rows), "workflow_runs": rows}
        class FixedClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.fromtimestamp(now.timestamp(), tz)

        with tempfile.TemporaryDirectory() as tmp:
            output = str(Path(tmp) / "receipt.json")
            with patch.dict(os.environ, {"GH_TOKEN": "mock_token_123456"}):
                with patch.object(a358, "datetime", FixedClock):
                    with patch.object(a358, "_get", side_effect=[
                        {"state": workflow_state}, payload]):
                        with patch.object(a358, "dedupe_issue", return_value="ALREADY_REPORTED") as notify:
                            args = ["--output", output] + (["--notify"] if notification else [])
                            code = a358.main(args)
            receipt = json.loads(Path(output).read_text(encoding="utf-8"))
            if notification:
                notify.assert_called_once_with(receipt["status"], receipt, "mock_token_123456")
            else:
                notify.assert_not_called()
        return code, receipt

    def test_cli_api_day_incomplete_is_unverified_nonzero_not_p1(self):
        code, result = self._run_cli_at(at(11, 4), [],
                                        payload={"total_count": 12, "workflow_runs": []})
        self.assertEqual(3, code)
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual("SCHEDULE_API_DAY_INCOMPLETE", result["reason"])

    def test_cli_unknown_calendar_is_unverified_nonzero_not_p1(self):
        self.calendar_day.return_value = "NO_VERIFICADO"
        code, result = self._run_cli_at(at(11, 4), [])
        self.assertEqual(3, code)
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual("OBSERVATION_CALENDAR_UNVERIFIED", result["reason"])

    def test_cli_unknown_workflow_state_cannot_claim_verified_cadence(self):
        code, result = self._run_cli_at(at(11, 4), [run(10, 37), run(10, 47)],
                                        workflow_state="NO_VERIFICADO")
        self.assertEqual(3, code)
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual("WORKFLOW_STATE_UNVERIFIED", result["reason"])

    def test_cli_before_two_mature_slots_is_legitimate_waiting(self):
        for now, rows in ((at(10, 40), []), (at(10, 52), []),
                          (at(10, 55), [run(10, 38), run(10, 39)])):
            with self.subTest(now=now):
                code, result = self._run_cli_at(now, rows)
                self.assertEqual(0, code)
                self.assertEqual("NO_VERIFICADO", result["status"])
                self.assertLess(result["mature_expected_slots"], 2)

    def test_cli_two_mature_but_one_genuine_slot_unverified_nonzero_not_p1(self):
        code, result = self._run_cli_at(at(11, 4), [run(10, 37)])
        self.assertEqual(3, code)
        self.assertEqual("NO_VERIFICADO", result["status"])
        self.assertEqual("INSUFFICIENT_IN_SESSION_SCHEDULE_EVIDENCE", result["reason"])
        self.assertEqual(1, result["missing_mature_run_lower_bound"])

    def test_cli_proven_p1_stays_nonzero_even_when_workflow_metadata_unknown(self):
        for state in ("active", "NO_VERIFICADO"):
            with self.subTest(state=state):
                code, result = self._run_cli_at(at(11, 4), [], workflow_state=state,
                                                notification=True)
                self.assertEqual(2, code)
                self.assertEqual("P1_SCHEDULE_SILENT", result["status"])
                self.assertEqual("TWO_MATURE_SLOTS_WITHOUT_RUN", result["reason"])

    def test_receipt_exit_code_cannot_accept_a_claim_without_evidence(self):
        result = {"status": "RECENT_SCHEDULE_OBSERVED", "workflow_state": "active",
                  "api_day_covered": True, "latest_two_mature_slots_compatible": True}
        self.assertEqual(0, a358.receipt_exit_code(result))
        for key, value in (("workflow_state", None), ("api_day_covered", False),
                           ("latest_two_mature_slots_compatible", False)):
            with self.subTest(key=key):
                self.assertEqual(3, a358.receipt_exit_code({**result, key: value}))

    def test_cli_two_genuine_compatible_slots_or_closed_day_are_success(self):
        code, result = self._run_cli_at(at(11, 4), [run(10, 37), run(10, 47)])
        self.assertEqual(0, code)
        self.assertEqual("RECENT_SCHEDULE_OBSERVED", result["status"])
        self.assertEqual("NO_VERIFICADO", result["market_watch_runtime_recovered"])
        self.calendar_day.return_value = "CLOSED"
        code, result = self._run_cli_at(at(11, 4), [])
        self.assertEqual(0, code)
        self.assertEqual("NOT_APPLICABLE_CLOSED", result["status"])

    def test_unknown_exception_text_is_never_emitted(self):
        self.assertEqual("A358_VALUE_ERROR",
                         a358.safe_error_class(ValueError("private body/token/url")))

    def test_unknown_workflow_state_does_not_become_false_disabled(self):
        result = a358.classify([], at(10, 40), workflow_state="NO_VERIFICADO")
        self.assertEqual("NO_VERIFICADO", result["status"])

    def test_post_url_pinned(self):
        with self.assertRaisesRegex(ValueError, "A358_INVALID_POST_TARGET"):
            a358._post("https://example.org/", {}, "mock")


if __name__ == "__main__":
    unittest.main()


