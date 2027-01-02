"""Legacy hourly publication is not an authority for raw evidence disposal."""
from datetime import datetime, timedelta, timezone


def legacy_hourly_cleanup_hold(retention_days, now, retention_tz):
    """No file scan or deletion without a separately verified exact archive.

    The public daily file is deliberately sanitized, capped to 24 hourly
    views, and may omit original raw JSON/Markdown or even whole hours.
    A successful GitHub push of that view cannot establish raw custody.
    """
    if type(retention_days) is not int or retention_days < 1:
        raise ValueError("RETENTION_DAYS_MUST_BE_POSITIVE")
    clock = now if now is not None else datetime.now(timezone.utc)
    if not isinstance(clock, datetime) or clock.tzinfo is None or clock.utcoffset() is None:
        raise ValueError("RETENTION_NOW_MUST_HAVE_TIMEZONE")
    cutoff = (clock.astimezone(retention_tz).date() -
              timedelta(days=retention_days)).isoformat()
    return {
        "status": "BLOCKED_EXACT_ARCHIVE_UNVERIFIED",
        "reason": "SANITIZED_DAILY_NOT_BYTE_EQUIVALENT_RAW_ARCHIVE",
        "retention_days": retention_days,
        "cutoff_exclusive": cutoff,
        "inventory": "NOT_REQUESTED",
        "deleted_files": 0,
        "deleted_bytes": 0,
        "skipped": [],
    }
