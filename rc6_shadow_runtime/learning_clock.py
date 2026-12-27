"""Market-wide SHADOW-only learning window. Never used for PAPER admission."""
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
