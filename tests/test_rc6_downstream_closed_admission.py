"""Global factual close admission through the single audited clock owner."""
from datetime import datetime
from zoneinfo import ZoneInfo

from co_market_sessions_hf6 import postclose_phase_status, postclose_window


def test_downstream_learning_closed_uses_all_native_market_clocks():
    art = ZoneInfo("America/Argentina/Buenos_Aires")
    def at(hour, minute, day=22):
        return datetime(2026, 12, day, hour, minute, tzinfo=art)
    begin, end = postclose_window(at(12, 0).date())
    assert (begin, end) == (at(18, 23), at(18, 30))
    for clock in (at(9, 29), at(9, 30), at(17, 10), at(17, 59),
                  at(18, 0), at(18, 22), at(18, 30), at(15, 0, day=8),
                  at(18, 23, day=25), at(18, 23, day=26)):
        assert postclose_phase_status(clock)[0] is False
    for clock in (at(18, 23), at(18, 29)):
        assert postclose_phase_status(clock) == (True, "VERIFIED_PPT_CLOSE")
