"""Project the actual exporter schema, preserving unknown success clocks."""
from datetime import datetime, timezone
from types import SimpleNamespace

from rc6_trader_dashboard.datasets import artifact
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.views_system import render


def test_scheduler_exporter_fields_are_visible_without_inventing_success():
    stamp = datetime(2026, 10, 21, 14, 35, tzinfo=timezone.utc)
    payload = {"state": "OK", "recorded_at": stamp.isoformat(), "timers": [
        {"unit": "porota-example-rc6.timer", "enabled_state": "enabled",
         "active_state": "active", "next_elapse": "Wed 2026-10-21 14:35:00 UTC",
         "last_trigger": "Wed 2026-10-21 14:35:00 UTC", "description": "Example",
         "service_active_enter": stamp.isoformat(), "last_result": "success"}]}
    projection = SimpleNamespace(now=stamp, offset=0,
                                 bounded_file=lambda *_args, **_kwargs: (payload, "AVAILABLE"))
    page = artifact(projection, "scheduler")
    row = page.rows[0]
    assert (row["state"], row["freshness"], row["enabled"], row["active"]) == (
        "TIMER_ACTIVE", "FRESH", "enabled", "active")
    assert row["next_run"] == stamp.isoformat()
    assert row["last_run"] == stamp.isoformat()
    assert row.get("last_success") is None


def test_scheduler_explains_the_infinite_monotonic_sentinel():
    stamp = datetime(2026, 10, 21, 14, 35, tzinfo=timezone.utc)
    payload = {"state": "OK", "recorded_at": stamp.isoformat(), "timers": [
        {"unit": "porota-calendar.timer", "enabled_state": "enabled", "active_state": "active",
         "next_elapse": "Wed 2026-10-21 14:40:00 UTC", "next_elapse_monotonic": "infinity"},
        {"unit": "porota-monotonic.timer", "enabled_state": "enabled", "active_state": "active",
         "next_elapse_monotonic": "1h 30min", "next_elapse_monotonic_at": "2026-10-21T14:45:00+00:00"},
    ]}
    projection = SimpleNamespace(now=stamp, offset=0, filters={},
                                 bounded_file=lambda *_args, **_kwargs: (payload, "AVAILABLE"))

    html = render(projection, BY_KEY["sistema"], "scheduler")

    assert "<dd>Sin plazo monotónico programado (systemd informa infinity)</dd>" in html
    assert "<dd>infinity</dd>" not in html
    assert "<dd>1h 30min</dd>" in html
    assert "<time datetime='2026-10-21T14:40:00+00:00'>21/10/2026 11:40:00 ART</time>" in html
    assert "<time datetime='2026-10-21T14:45:00+00:00'>21/10/2026 11:45:00 ART</time>" in html
    assert artifact(projection, "scheduler").rows[0]["next_elapse_monotonic"] == "infinity"
