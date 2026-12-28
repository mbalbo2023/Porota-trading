"""Independent clock and cadence checks; no campaign dependency."""
from datetime import datetime, timedelta, timezone
import unittest
import rc6_scheduler_snapshot as scheduler

class Scheduler(unittest.TestCase):
    def test_actual_cadence_and_closed_reuse(self):
        now = datetime(2026, 11, 22, 19, 25, tzinfo=timezone.utc)
        captured = now - timedelta(seconds=400)
        self.assertEqual(scheduler.freshness_budget(captured, now, 32), 855)
        self.assertEqual(scheduler.freshness_budget(captured, now, 2), 315)
        open_at = datetime(2026, 11, 20, 15, 25, tzinfo=timezone.utc)
        self.assertEqual(scheduler.freshness_budget(open_at, open_at, 32), 315)

    def test_monotonic_deadlines_never_invent_a_clock(self):
        now = datetime(2026, 11, 22, 19, 25, tzinfo=timezone.utc)
        self.assertEqual(scheduler.monotonic_target("1min 15s 500ms", wall=now, monotonic=70),
                         now + timedelta(seconds=5.5))
        for value in ("infinity", "0", "11s invalid", "1s", None):
            self.assertIsNone(scheduler.monotonic_target(value, wall=now, monotonic=70))
