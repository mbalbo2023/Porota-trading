"""Audit clock and cadence parity independent of any SHADOW implementation."""
from datetime import datetime
from pathlib import Path
import subprocess
import sys

import pytest

from rc6_observation_clock import POLL_SECONDS, session_context

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("at", "phase", "day", "cutoff"), [
    ("2026-12-23T13:14:59Z", "CLOSED", "2026-12-23", "2026-12-22T20:00:00+00:00"),
    ("2026-12-23T13:15:00Z", "PREOPEN", "2026-12-23", "2026-12-22T20:00:00+00:00"),
    ("2026-12-23T13:30:00Z", "OPEN", "2026-12-23", "2026-12-22T20:00:00+00:00"),
    ("2026-12-23T19:59:59Z", "OPEN", "2026-12-23", "2026-12-22T20:00:00+00:00"),
    ("2026-12-23T20:00:00Z", "CLOSED", "2026-12-28", "2026-12-23T20:00:00+00:00"),
    ("2026-12-25T14:00:00Z", "CLOSED", "2026-12-28", "2026-12-23T20:00:00+00:00"),
    ("2026-12-26T14:00:00Z", "CLOSED", "2026-12-28", "2026-12-23T20:00:00+00:00"),
])
def test_shared_clock_preserves_exact_phase_opening_and_prior_operational_close(at, phase, day, cutoff):
    result = session_context(at)
    assert result == {"phase": phase, "session": day,
                      "opening": datetime.fromisoformat(day+"T13:30:00+00:00"),
                      "cutoff": datetime.fromisoformat(cutoff)}


def test_shared_clock_is_fail_closed_for_naive_or_unaudited_time():
    with pytest.raises(ValueError, match="AWARE_TIMESTAMP_REQUIRED"):
        session_context("2026-12-23T13:30:00")
    with pytest.raises(ValueError, match="CALENDAR"):
        session_context("2027-01-01T12:00:00Z")


def test_clock_is_importable_with_all_shadow_imports_denied_and_old_exports_keep_identity():
    # Child process proves an engine is not imported just to calculate a clock.
    child = """
import sys
from importlib.abc import MetaPathFinder
class DenyShadow(MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname.startswith('rc6_shadow_runtime'):
            raise RuntimeError('SHADOW_NOT_ALLOWED_IN_OBSERVATION_CLOCK')
sys.meta_path.insert(0, DenyShadow())
from rc6_observation_clock import session_context, POLL_SECONDS
assert POLL_SECONDS == 30
assert session_context('2026-12-25T14:00:00Z')['session'] == '2026-12-28'
assert not any(k.startswith('rc6_shadow_runtime') for k in sys.modules)
"""
    subprocess.run([sys.executable, "-B", "-c", child], cwd=ROOT, check=True)
    from rc6_shadow_runtime.worker import session_context as old_clock
    from rc6_shadow_runtime.timing import POLL_SECONDS as old_cadence
    assert old_clock is session_context and old_cadence == POLL_SECONDS == 30


@pytest.mark.parametrize("at,expected", [
    ("2026-12-30T16:59:59-03:00", None),
    ("2026-12-30T17:00:00-03:00", "2026-12-30"),
    ("2026-12-30T23:59:59-03:00", "2026-12-30"),
    ("2026-12-31T18:23:00-03:00", None),
    ("2027-01-01T18:23:00-03:00", None),
    ("2027-01-04T18:23:00-03:00", None),
])
def test_completed_session_does_not_manufacture_next_session(at, expected):
    from rc6_observation_clock import completed_session_today
    assert completed_session_today(at) == expected
    if at != "2026-12-30T16:59:59-03:00":
        with pytest.raises(ValueError, match="AUDITED_CALENDAR_UNAVAILABLE"):
            session_context(at)
    else:
        assert session_context(at)["session"] == "2026-12-30"
