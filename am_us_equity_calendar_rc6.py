"""Calendario de admisión para subyacentes estadounidenses de CEDEARs.

El horario y los cierres se aplican solamente a aperturas PAPER de CEDEARs.
La observación de libro BYMA y la supervisión de salidas continúan aunque no
haya rueda del subyacente. Fuera del año auditado el resultado es fail-closed.
"""
from __future__ import annotations

from datetime import date, datetime, time
from types import MappingProxyType
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")

# Cierres completos regulares NYSE/Nasdaq 2026. Se versionan explícitamente
# para no depender de red ni de una inferencia de feriados durante la rueda.
US_EQUITY_FULL_CLOSURES_2026 = frozenset({
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03",
    "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07",
    "2026-11-26", "2026-12-25",
})
# Las sesiones acortadas también se bloquean al cierre regular del subyacente.
# Fuente auditada: Nasdaq Trader, US Equity and Options Markets Holiday Schedule 2026.
US_EQUITY_EARLY_CLOSES_2026 = frozenset({"2026-11-27", "2026-12-24"})

# Regular US equity sessions only: both official exchanges agree on the
# 2027 full closures and 13:00 ET early close below. No authority for options,
# extended/overnight sessions, BYMA, A3, or future unaudited years.
US_EQUITY_2027_SOURCES = (
    "https://www.nyse.com/trade/hours-calendars",
    "https://www.nasdaq.com/market-activity/stock-market-holiday-schedule",
)
US_EQUITY_FULL_CLOSURES_2027 = frozenset({
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26",
    "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06",
    "2027-11-25", "2027-12-24",
})
US_EQUITY_EARLY_CLOSES_2027 = frozenset({"2027-11-26"})

# Pair each year with its own immutable complete regular-session calendar.
_CALENDARS = MappingProxyType({
    2026: (US_EQUITY_FULL_CLOSURES_2026, US_EQUITY_EARLY_CLOSES_2026),
    2027: (US_EQUITY_FULL_CLOSURES_2027, US_EQUITY_EARLY_CLOSES_2027),
})
AUDITED_YEARS = frozenset(_CALENDARS)

REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)


def us_equity_year_audited(day: date) -> bool:
    """Exact date in a reviewed year; a datetime is not a session date."""
    return type(day) is date and day.year in AUDITED_YEARS


def us_equity_business_day(day: date) -> bool:
    """True sólo si el día pertenece al calendario US equity auditado."""
    return (us_equity_year_audited(day) and day.weekday() < 5
            and day.isoformat() not in _CALENDARS[day.year][0])


def us_equity_regular_session(day: date) -> tuple[datetime, datetime] | None:
    """One reviewed regular-session interval, aware in America/New_York."""
    if not us_equity_business_day(day):
        return None
    end = EARLY_CLOSE if day.isoformat() in _CALENDARS[day.year][1] else REGULAR_CLOSE
    return datetime.combine(day, REGULAR_OPEN, NY_TZ), datetime.combine(day, end, NY_TZ)


def _local_clock(now: datetime | None) -> datetime | None:
    if now is None:
        return datetime.now(NY_TZ)
    try:
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            return None
        return now.astimezone(NY_TZ)
    except (ValueError, TypeError, OverflowError):
        return None


def _phase(local: datetime | None) -> str:
    if local is None:
        return "CLOCK_UNVERIFIED"
    if not us_equity_year_audited(local.date()):
        return "UNAUDITED_YEAR"
    session = us_equity_regular_session(local.date())
    if session is None:
        return "WEEKEND" if local.weekday() >= 5 else "HOLIDAY"
    opening, closing = session
    if local < opening:
        return "PREOPEN"
    if local >= closing:
        return "CLOSED"
    return "OPEN"


def us_equity_phase(now: datetime | None = None) -> str:
    """Devuelve OPEN sólo dentro de una sesión regular US auditada."""
    return _phase(_local_clock(now))


def cedear_opening_gate(asset_class: str, now: datetime | None = None) -> tuple[bool, str]:
    """No bloquea acciones argentinas; CEDEARs requieren subyacente US abierto."""
    family = str(asset_class or "").upper()
    if family not in {"CEDEAR", "CEDEARS"}:
        return True, ""
    phase = us_equity_phase(now)
    if phase == "OPEN":
        return True, ""
    return False, f"CEDEAR_UNDERLYING_US_{phase}"


def calendar_status(now: datetime | None = None) -> dict:
    local = _local_clock(now)
    phase = _phase(local)
    return {
        "market": "US_EQUITY",
        "audited_year": local.year if local is not None and us_equity_year_audited(local.date()) else None,
        "phase": phase,
        "open_for_cedear_entries": phase == "OPEN",
        "policy": "FAIL_CLOSED_OUTSIDE_REGULAR_US_SESSION",
    }
