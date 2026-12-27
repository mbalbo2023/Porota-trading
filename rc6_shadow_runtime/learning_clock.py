"""Market-wide SHADOW-only learning window. Never used for PAPER admission."""
import ak_byma_calendar as calendar
from co_market_sessions_hf6 import TZ, byma_paper_spot_phase
from rc6_dynamic_universe.common import stamp


def downstream_learning_closed(as_of):
    """CLOSED learning must not contend with any audited native market window.

    BYMA spot is an admission clock, not the end of A3 or US observation.
    This guard is SHADOW-only: it cannot change a PAPER decision or timer.
    """
    from co_market_sessions_hf6 import A3_SESSIONS, phase_for
    from am_us_equity_calendar_rc6 import us_equity_phase
    local = stamp(as_of).astimezone(TZ)
    if local.year not in calendar.ANIOS_AUDITADOS:
        return False
    us_phase = us_equity_phase(local)
    if us_phase in {"OPEN", "UNAUDITED_YEAR"}:
        return False
    if calendar.es_dia_habil_operativo(local.date()):
        if byma_paper_spot_phase(local) != "CLOSED":
            return False
        if any(phase_for(session, local) != "CLOSED" for session in A3_SESSIONS.values()):
            return False
    return True


