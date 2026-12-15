"""Clock and freshness contract for the existing RC6 systemd export."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo

INTERVAL_SECONDS = 5 * 60
ACCURACY_SECONDS = 15
CLOSED_REUSE_SECONDS = 9 * 60
EXPORT_UNIT = "porota-scheduler-export-rc6.timer"
_UNITS = {"w": 604800, "d": 86400, "h": 3600, "min": 60, "s": 1,
          "ms": .001, "us": .000001, "µs": .000001}
_TERM = re.compile(r"(\d+(?:\.\d+)?)(min|ms|us|µs|[wdhs])")


def instant(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def systemd_clock(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def execution_state(properties, trigger):
    """Interpret systemd's execution evidence independently of timer state."""
    load = properties.get("LoadState")
    if load in {"not-found", "masked"}:
        return "UNIT_UNAVAILABLE"
    if load != "loaded":
        return "UNKNOWN"
    code = properties.get("ExecMainCode")
    if code == "0" and properties.get("Result") == "exec-condition":
        return "SKIPPED_BY_CONDITION"
    if code in {"1", "2", "3"}:
        return "COMPLETED"
    started = systemd_clock(properties.get("ExecMainStartTimestamp"))
    if started and properties.get("SubState") in {"start", "running"}:
        return "RUNNING"
    finished = systemd_clock(properties.get("ExecMainExitTimestamp"))
    if (code == "0" and not started and not finished and not systemd_clock(trigger)
            and properties.get("ActiveState") == "inactive"):
        return "NO_EXECUTION_OBSERVED"
    return "UNKNOWN"


def scheduled_export_published(row, captured):
    """A current export proves publication during the scheduled invocation."""
    if (row.get("unit") != EXPORT_UNIT or row.get("service") != EXPORT_UNIT[:-6] + ".service"
            or row.get("execution_state") != "RUNNING"
            or row.get("service_sub_state") != "start"
            or row.get("last_result") != "unknown"):
        return False
    trigger = systemd_clock(row.get("last_trigger"))
    started = systemd_clock(row.get("service_started_at"))
    return bool(captured and trigger and started
                and 0 <= (started - trigger).total_seconds() <= ACCURACY_SECONDS
                and 0 <= (captured - started).total_seconds() <= INTERVAL_SECONDS)


def observation_calendar(day):
    """Bound the 05-Dec Market Watch review to its exact 2026 calendar.

    This module is staged separately on the host. Keep calendar resolution
    local and lazy so an incomplete checkout cannot disable the full export.
    No market admission or source-session contract consumes this review.
    """
    if type(day) is not date or day.year != 2026:
        return None
    path = Path(__file__).with_name("ak_byma_calendar.py")
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as source:
            meta = os.fstat(source.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > 65536:
                return None
            raw = source.read(65537)
        blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + bytes(1) + raw).hexdigest()
        if len(raw) != meta.st_size or blob != "add88988456ba8d327c0a239d1172a9a45b36bc2":
            return None
        import ak_byma_calendar as calendar
        if (Path(calendar.__file__).absolute() != path.absolute() or day.year not in calendar.ANIOS_AUDITADOS
                or calendar.FUENTE_OFICIAL != "https://www.byma.com.ar/mercado/calendario-bursatil"
                or calendar.CALENDARIO_ACTUALIZADO_EL != date(2026, 10, 14)):
            return None
        review = date(2026, 12, 5)
        audited = review if day >= review else calendar.CALENDARIO_ACTUALIZADO_EL
        return calendar if 0 <= (day - audited).days <= 60 else None
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        return None


def snapshot_phase(now):
    if now.tzinfo is None:
        return "UNKNOWN"
    day = now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date()
    if observation_calendar(day) is None:
        return "UNKNOWN"
    try:
        from co_market_sessions_hf6 import byma_paper_spot_phase
    except ImportError:
        return "UNKNOWN"
    return byma_paper_spot_phase(now)


def freshness_budget(captured, now, count):
    # A closed-market tick can intentionally reuse a previous snapshot. Once
    # its reuse window ends, the following scheduled tick must refresh it.
    reuse = (CLOSED_REUSE_SECONDS if captured and count >= 20
             and snapshot_phase(now) == snapshot_phase(captured) == "CLOSED" else 0)
    return INTERVAL_SECONDS + ACCURACY_SECONDS + reuse


def monotonic_target(value, *, wall, monotonic):
    """Convert the systemd uptime deadline at observation time, not on read."""
    if not isinstance(value, str) or not value or len(value) > 128:
        return None
    parts = [_TERM.fullmatch(part) for part in value.split()]
    if not parts or not all(parts):
        return None
    tick = sum(float(part[1]) * _UNITS[part[2]] for part in parts)
    try:
        if tick >= monotonic:
            return wall + timedelta(seconds=tick - monotonic)
    except OverflowError:
        pass
    return None
