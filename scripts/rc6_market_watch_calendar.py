"""BYMA observation day shared by the GitHub runner and its cadence watchdog."""
from datetime import date

if __package__:
    from scripts.rc6_a669_ppi_day_slot_guard import (
        BYMA_OFFICIAL_CALENDAR_SOURCE, CALENDAR_AUDIT_MAX_AGE_DAYS, CALENDAR_GIT_BLOB,
        LIMITED_NO_SETTLEMENT_REASONS, PRODUCT_CALENDAR_ROOT, _load_product_module,
        pinned_engine_ok,
    )
else:  # Historical direct-script invocation.
    from rc6_a669_ppi_day_slot_guard import (
        BYMA_OFFICIAL_CALENDAR_SOURCE, CALENDAR_AUDIT_MAX_AGE_DAYS, CALENDAR_GIT_BLOB,
        LIMITED_NO_SETTLEMENT_REASONS, PRODUCT_CALENDAR_ROOT, _load_product_module,
        pinned_engine_ok,
    )

# The December 2026 dates and footnotes at BYMA_OFFICIAL_CALENDAR_SOURCE
# were checked on 05-Dec against this exact product blob.
# This control-plane review covers observation only. Keep the frozen product
# calendar's own audit date for decisions predating the review.
OBSERVATION_REVIEWED_ON = date(2026, 12, 5)


def observation_day(day, root=PRODUCT_CALENDAR_ROOT):
    """Check source and date independent of the intraday clock and PAPER entry."""
    if day.weekday() >= 5:
        return "CLOSED"
    if not pinned_engine_ok(root / "ak_byma_calendar.py", CALENDAR_GIT_BLOB):
        return "NO_VERIFICADO"
    try:
        calendar = _load_product_module(root, "ak_byma_calendar.py", "watch_calendar")
        reviewed = (OBSERVATION_REVIEWED_ON if day >= OBSERVATION_REVIEWED_ON
                    else calendar.CALENDARIO_ACTUALIZADO_EL)
        if (calendar.FUENTE_OFICIAL != BYMA_OFFICIAL_CALENDAR_SOURCE
                or day.year not in calendar.ANIOS_AUDITADOS
                or not 0 <= (day - reviewed).days <= CALENDAR_AUDIT_MAX_AGE_DAYS):
            return "NO_VERIFICADO"
        if calendar.es_dia_habil_operativo(day):
            return "REGULAR"
        if calendar.motivo_no_operativo(day) in LIMITED_NO_SETTLEMENT_REASONS:
            return "LIMITED_T1_SOURCE_ONLY"
        return "CLOSED"
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        return "NO_VERIFICADO"
