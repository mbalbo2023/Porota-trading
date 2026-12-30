"""Bounded terminal failure protocol for the existing 64-step release hook.

No success or retry authority. No raw exception, path, provider payload,
positions, credentials or arbitrary text crosses the parent boundary.
"""
from __future__ import annotations

PREFIX = "IOL_FUND_RELEASE_FAILURE="
SIGNATURE_PREFIX = "FCI_RELEASE_SOURCE_"
UNKNOWN = "FCI_RELEASE_SOURCE_REFRESH_FAILED"
REASONS_BY_EXIT = {
    1: frozenset({"COLLECTOR_UNEXPECTED_FAILURE"}),
    2: frozenset({"OBSERVATION_CUSTODY_REQUIRED", "OBSERVATION_RETIRED_CONFIGURATION",
                 "OBSERVATION_PATH_INVALID", "OBSERVATION_PATH_SYMLINK",
                 "OBSERVATION_PATH_NOT_DIRECTORY", "OBSERVATION_PATH_NOT_SINGLE_FILE",
                 "OBSERVATION_WRITER_CACHE_CONFLICT", "OBSERVATION_RETIRED_PATH",
                 "WRITER_ROOT_UNVERIFIED", "OBSERVATION_MODE_BLOCKED",
                 "FAMILY_COLLECTION_VALUE_ERROR", "FAMILY_COLLECTION_SQLITE_ERROR",
                 "FAMILY_COLLECTION_IO_ERROR", "FAMILY_COLLECTION_FAILED"}),
    75: frozenset({"COLLECTOR_OWNER_BUSY", "DISPATCH_ALREADY_CLAIMED"}),
    78: frozenset({"DISPATCH_INVALID", "DISPATCH_BUDGET_MISMATCH",
                   "COLLECTOR_OWNER_UNSAFE", "COLLECTOR_CUSTODY_UNSAFE"}),
    124: frozenset({"DISPATCH_EXPIRED", "COLLECTOR_DEADLINE_EXPIRED"}),
}
WRITER_REASONS = {"IOL_" + reason: reason for reason in REASONS_BY_EXIT[2]
                  if reason.startswith("OBSERVATION_") and reason != "OBSERVATION_MODE_BLOCKED"}
KNOWN_SIGNATURES = frozenset(SIGNATURE_PREFIX + reason for reasons in REASONS_BY_EXIT.values() for reason in reasons)


def emit_failure(code, reason):
    """Emit a single fixed reason associated with the actual child exit code."""
    if type(code) is int and type(reason) is str and reason in REASONS_BY_EXIT.get(code, ()):
        try:
            print(PREFIX + reason, flush=True)
        except (OSError, ValueError):
            pass  # Diagnostic transport must not change the existing exit.
    return code


def failure_signature(child):
    """Unknown, mismatched, duplicate or polluted child evidence stays unknown."""
    code, raw = getattr(child, "returncode", None), getattr(child, "stdout", None)
    if (type(code) is not int or code not in REASONS_BY_EXIT or
            type(raw) is not str or not 0 < len(raw) <= 256):
        return UNKNOWN
    lines = raw.splitlines()
    if len(lines) != 1 or not lines[0].startswith(PREFIX):
        return UNKNOWN
    reason = lines[0][len(PREFIX):]
    return SIGNATURE_PREFIX + reason if reason in REASONS_BY_EXIT[code] else UNKNOWN
