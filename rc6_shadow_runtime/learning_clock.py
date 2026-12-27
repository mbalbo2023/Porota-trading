"""Market-wide SHADOW-only learning window. Never used for PAPER admission."""
from dataclasses import dataclass
from datetime import date
from enum import Enum

import ak_byma_calendar as calendar
from co_market_sessions_hf6 import TZ, byma_paper_spot_phase
from rc6_dynamic_universe.common import stamp


def downstream_learning_closed(as_of):
    """Only today's audited postclose can admit SHADOW or a bounded drain.

    CLOSED on a nontrading day is not a learning window. BYMA spot is an
    admission clock, not the end of A3 or US observation. The canonical
    postclose opening includes the source EOD publication cushion.
    """
    from co_market_sessions_hf6 import A3_SESSIONS, phase_for
    from am_us_equity_calendar_rc6 import us_equity_phase
    local = stamp(as_of).astimezone(TZ)
    if (local.year not in calendar.ANIOS_AUDITADOS
            or not calendar.es_dia_habil_operativo(local.date())):
        return False
    from scripts.rc6_source_cycle_dispatch import postclose_window
    if local < postclose_window(local.date())[0]:
        return False
    if us_equity_phase(local) not in {"CLOSED", "HOLIDAY", "WEEKEND"}:
        return False
    return (byma_paper_spot_phase(local) == "CLOSED"
            and all(phase_for(session, local) == "CLOSED" for session in A3_SESSIONS.values()))


def postclose_session(as_of):
    """Today's session identity when (and only when) the canonical gate admits."""
    at = stamp(as_of)
    return at.astimezone(TZ).date().isoformat() if downstream_learning_closed(at) else None


def postclose_admission_session(as_of):
    """A fresh daily batch must start in the same canonical slot as CF."""
    session = postclose_session(as_of)
    if session is None:
        return None
    from scripts.rc6_source_cycle_dispatch import phase_status
    return session if phase_status(stamp(as_of), "postclose_snapshot")[0] else None


def workload_reason(as_of):
    """Calendar authority only; does not attest that any learning took place."""
    local = stamp(as_of).astimezone(TZ)
    if local.year not in calendar.ANIOS_AUDITADOS:
        return "UNAUDITED_CALENDAR"
    if not calendar.es_dia_habil_operativo(local.date()):
        return "NO_TRADING_SESSION"
    if byma_paper_spot_phase(local) == "OPEN":
        return "OPEN_CAPTURE_ONLY"
    if postclose_session(local) is None:
        return "POSTCLOSE_NOT_DUE"
    return "POSTCLOSE_ELIGIBLE" if postclose_admission_session(local) else "POSTCLOSE_WINDOW_MISSED"



@dataclass(frozen=True)
class PhaseRunScope:
    """One session and one lane, not a scheduler, lock or runtime receipt."""

    session: str
    lane: str

    def __post_init__(self):
        try:
            if (date.fromisoformat(self.session).isoformat() != self.session
                    or self.lane not in ("OPEN_CAPTURE", "POSTCLOSE_BATCH")):
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("SHADOW_PHASE_RUN_SCOPE_INVALID") from None


class PhaseRunExit(Enum):
    """Diagnostic only: none of these values is a runtime/learning receipt."""

    OUTSIDE_SCOPE = "OUTSIDE_SCOPE"
    DAILY_NOT_ADMITTED = "DAILY_NOT_ADMITTED"
    BATCH_OWNER_RELEASED = "BATCH_OWNER_RELEASED"
    FAIL_CLOSED = "FAIL_CLOSED"
    STOP_REQUESTED = "STOP_REQUESTED"


def fresh_phase_run_scope(as_of):
    """Calendar-only launch intent; never invent work or a completion proof."""
    reason = workload_reason(as_of)
    lane = {"OPEN_CAPTURE_ONLY": "OPEN_CAPTURE",
            "POSTCLOSE_ELIGIBLE": "POSTCLOSE_BATCH"}.get(reason)
    return (PhaseRunScope(stamp(as_of).astimezone(TZ).date().isoformat(), lane)
            if lane is not None else None)


def phase_run_scope_permits(scope, as_of):
    """Allow the pinned lane only; a late batch still requires DailyWork.admit.

    Extending a running batch or resuming an exactly proven PENDING receipt
    is not a new fresh-launch window. No provider or source I/O here.
    """
    if type(scope) is not PhaseRunScope:
        raise ValueError("SHADOW_PHASE_RUN_SCOPE_INVALID")
    if stamp(as_of).astimezone(TZ).date().isoformat() != scope.session:
        return False
    reason = workload_reason(as_of)
    return (reason == "OPEN_CAPTURE_ONLY" if scope.lane == "OPEN_CAPTURE"
            else reason in {"POSTCLOSE_ELIGIBLE", "POSTCLOSE_WINDOW_MISSED"})
