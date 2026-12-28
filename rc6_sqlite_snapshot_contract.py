"""Neutral SQLite evidence failure type; no capture, storage or runtime dependency."""


class SnapshotError(ValueError):
    """Sanitized failure reason, without private paths or SQLite details."""
