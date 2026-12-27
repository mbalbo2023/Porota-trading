"""Shared audited observation clock; no engine, I/O or decision authority."""
from datetime import datetime, timedelta, timezone

import ak_byma_calendar as calendar
from co_market_sessions_hf6 import (TZ, BYMA_PAPER_SPOT_OPEN,
    BYMA_PAPER_SPOT_CLOSE, byma_paper_spot_phase)
from rc6_dynamic_universe.common import stamp

POLL_SECONDS = 30


def session_context(as_of):
    """Existing audited BYMA calendar, never a synthetic weekday calendar."""
    at = stamp(as_of)
    local = at.astimezone(TZ)
    day = local.date()
    if local.time().replace(tzinfo=None) >= BYMA_PAPER_SPOT_CLOSE:
        day += timedelta(days=1)
    for _ in range(370):
        if calendar.es_dia_habil_operativo(day):
            break
        day += timedelta(days=1)
    else:
        raise ValueError("AUDITED_CALENDAR_UNAVAILABLE")
    previous = day - timedelta(days=1)
    for _ in range(370):
        if calendar.es_dia_habil_operativo(previous):
            break
        previous -= timedelta(days=1)
    else:
        raise ValueError("AUDITED_PREVIOUS_SESSION_UNAVAILABLE")
    return {"session": day.isoformat(),
        "opening": datetime.combine(day, BYMA_PAPER_SPOT_OPEN, TZ).astimezone(timezone.utc),
        "cutoff": datetime.combine(previous, BYMA_PAPER_SPOT_CLOSE, TZ).astimezone(timezone.utc),
        "phase": byma_paper_spot_phase(at)}
