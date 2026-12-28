"""The same bounded December observation review applies on host and in PAPER."""
from datetime import datetime, timedelta
import hashlib
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

import ak_byma_calendar as calendar
import rc6_market_watch_silence as watch
import rc6_scheduler_snapshot as scheduler


NOW = datetime.fromisoformat("2026-12-15T15:03:00-03:00")


def test_expired_original_calendar_does_not_silence_the_scheduled_probe(tmp_path, monkeypatch):
    # Historical producer behavior, with synthetic admission and fake transport.
    monkeypatch.setattr(watch, "producer_block_reason", lambda: None)
    fetch, send = Mock(return_value=NOW - timedelta(minutes=26)), Mock(return_value="123")
    result = watch.tick(now=NOW, path=tmp_path / "watch.json", fetch=fetch, send=send)
    assert result["status"] == "SILENT" and result["delivery"] == "SENT"
    fetch.assert_called_once_with()
    send.assert_called_once()
    assert watch.tick(now=NOW, path=tmp_path / "watch.json", fetch=fetch, send=send)["delivery"] == "NO_TRANSITION"
    send.assert_called_once()
    assert scheduler.snapshot_phase(NOW) == "OPEN"
    assert scheduler.freshness_budget(NOW, NOW, 32) == 315
    closed = NOW.replace(hour=18)
    assert scheduler.snapshot_phase(closed) == "CLOSED"
    assert scheduler.freshness_budget(closed - timedelta(minutes=5), closed, 32) == 855


@pytest.mark.parametrize("stamp, active, phase", [
    ("2026-10-13T14:00", False, "UNKNOWN"),
    ("2026-10-14T14:00", True, "OPEN"),
    ("2026-12-04T14:00", True, "OPEN"),
    ("2026-12-07T14:00", False, "CLOSED"),
    ("2026-12-14T10:15", False, "PREOPEN"),
    ("2026-12-15T11:01", False, "OPEN"),
    ("2026-12-15T11:02", True, "OPEN"),
    ("2026-12-15T17:14", True, "CLOSED"),
    ("2026-12-15T17:15", False, "CLOSED"),
    ("2026-12-24T14:00", False, "CLOSED"),
    ("2026-12-25T14:00", False, "CLOSED"),
    ("2026-12-31T14:00", False, "CLOSED"),
    ("2027-01-04T14:00", False, "UNKNOWN"),
])
def test_calendar_review_does_not_change_the_spot_clock_or_watch_window(stamp, active, phase):
    now = datetime.fromisoformat(stamp + "-03:00")
    assert watch.active_window(now) is active
    assert scheduler.snapshot_phase(now) == phase


def test_host_import_is_standalone_and_rejects_modified_missing_or_aliased_calendar(tmp_path):
    # Rootless stages this one module alongside the existing host checkout.
    root = Path(scheduler.__file__).parent
    raw = Path(calendar.__file__).read_bytes()
    assert hashlib.sha1(b"blob " + str(len(raw)).encode() + bytes(1) + raw).hexdigest() == (
        "add88988456ba8d327c0a239d1172a9a45b36bc2")
    for name in ("rc6_scheduler_snapshot.py", "ak_byma_t1_source_clock.py", "co_market_sessions_hf6.py"):
        (tmp_path / name).write_bytes((root / name).read_bytes())

    def phase():
        probe = ("import sys; sys.path.insert(0,sys.argv[1]); "
                 "from rc6_scheduler_snapshot import instant, snapshot_phase; "
                 "print(snapshot_phase(instant(sys.argv[2])))")
        return subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(tmp_path), NOW.isoformat()],
                              capture_output=True, text=True, check=True, timeout=5).stdout.strip()

    path = tmp_path / "ak_byma_calendar.py"
    assert phase() == "UNKNOWN"
    path.write_bytes(raw)
    assert phase() == "OPEN"
    path.write_bytes(raw + b"\n")
    assert phase() == "UNKNOWN"
    path.unlink()
    path.symlink_to(Path(calendar.__file__).resolve())
    assert phase() == "UNKNOWN"


def test_watch_rejects_unverified_module_without_fetching_or_notifying(tmp_path, monkeypatch):
    monkeypatch.setattr(calendar, "FUENTE_OFICIAL", "UNVERIFIED")
    fetch, send = Mock(), Mock()
    assert watch.tick(now=NOW, path=tmp_path / "state", fetch=fetch, send=send)["status"] == "OUTSIDE_WINDOW"
    assert scheduler.snapshot_phase(NOW) == "UNKNOWN"
    fetch.assert_not_called()
    send.assert_not_called()


def test_pending_run_cannot_hide_a_recent_genuine_run_or_refresh_a_stale_one(monkeypatch):
    # Historical producer behavior, with synthetic admission and fake transport.
    monkeypatch.setattr(watch, "producer_block_reason", lambda: None)
    import io
    import json
    base = dict(event="schedule", path=watch.WORKFLOW, head_branch="main",
                status="completed", run_attempt=1, run_started_at=NOW.isoformat())
    def check(minutes):
        def opener(request, timeout):
            assert "per_page=3" in request.full_url and timeout == 6
            runs = [dict(base, status="in_progress"), dict(base, run_attempt=2),
                    dict(base, run_started_at=(NOW - timedelta(minutes=minutes)).isoformat())]
            return io.BytesIO(json.dumps({"workflow_runs": runs}).encode())
        return watch.classify(NOW, watch.latest_schedule(opener=opener))
    assert check(10) == "OK"
    assert check(26) == "SILENT"
