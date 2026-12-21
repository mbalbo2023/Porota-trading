"""One immutable preopen per attempted morning checkpoint.

The previous close is a market-data boundary, not the time when we know
the daily bar. Keep the first cut for audit. Recheck incomplete IOL reads
only on the existing morning milestones. Both the worker and live selector
use the same locked evidence directory. Never rebuild during OPEN.
"""
from datetime import timedelta

from rc6_dynamic_universe.common import stamp


# Minutes before the existing spot open: preopen, snapshot and T-10.
MILESTONES = (45, 20, 10)


def window(context, at):
    """The latest due milestone, without replaying missed windows at startup."""
    if at >= context["opening"]:
        return None
    for minutes in reversed(MILESTONES):
        if at >= context["opening"] - timedelta(minutes=minutes):
            return minutes
    return None


def _incomplete(quality):
    return (quality.get("status") != "VERIFIED_INPUT" or quality.get("read_errors")
            or quality.get("unavailable_sources") or quality.get("truncated_sources")
            or quality.get("budget_exhausted"))


def _digests(frozen):
    return {k: v["digest"] for k, v in frozen["frozen"].items()}


def _read(files, name, source_id, context, at):
    value = files.read(name, compact_preopen=True)
    if value is None:
        return None
    if value["source_identity"] != source_id:
        raise ValueError("SHADOW_PREOPEN_SOURCE_IDENTITY_MISMATCH")
    for engine in ("EQUITY_SPOT", "SCALPING"):
        payload = value["frozen"][engine]["payload"]
        frozen_at = stamp(payload["frozen_at"])
        known = stamp(payload.get("knowledge_cutoff", payload["cutoff"]))
        if (stamp(payload["session_open"]) != context["opening"]
                or stamp(payload["cutoff"]) != context["cutoff"]
                or not context["cutoff"] <= known <= frozen_at <= at
                or frozen_at >= context["opening"]):
            raise ValueError("SHADOW_PREOPEN_INVALID_CLOCK")
    return value


def read_existing(files, *, source_id, context, at, iol):
    """Verify PAPER's committed preopen without rebuilding or modifying it."""
    stem = "preopen-" + context["session"]
    name = stem + ".json.gz"
    frozen = None
    if iol:
        for minutes in reversed(MILESTONES):
            candidate = f"{stem}-t{minutes}.json.gz"
            frozen = _read(files, candidate, source_id, context, at)
            if frozen is not None:
                name = candidate
                break
    if frozen is None:
        frozen = _read(files, name, source_id, context, at)
    return name, frozen


def resolve(files, *, source_id, context, at, iol, build):
    """Select the last committed revision, or build at most one eligible cut.

    The digest in the envelope is checked by EvidenceFiles before using it.
    A failed refresh that loses previously observed inputs leaves the older
    evidence intact. A small rejection receipt prevents retrying every tick.
    """
    stem = "preopen-" + context["session"]
    due = window(context, at) if iol else None
    name, frozen = read_existing(files, source_id=source_id, context=context, at=at, iol=iol)
    if at >= context["opening"]:
        return name, frozen
    if frozen is not None:
        if due is None:
            return name, frozen
        quality = frozen["quality"]
        previous = quality.get("morning_minutes")
        if previous is not None and (previous <= due or not _incomplete(quality)):
            return name, frozen
        candidate = f"{stem}-t{due}.json.gz"
        rejected_name = f"{stem}-t{due}-rejected.json"
        rejected = files.read(rejected_name)
        if rejected is not None:
            if (rejected["source_identity"] != source_id or rejected["retained"] != _digests(frozen)
                    or stamp(rejected["as_of"]) > at):
                raise ValueError("SHADOW_PREOPEN_INVALID_REVIEW")
            return name, frozen
        previous_digests = _digests(frozen)
        # A full market cut is large. Release the decoded old rows before
        # allocating their successor. Re-open the original only on failure.
        del frozen
        updated = build(at)
        next_quality = updated["quality"]
        loss = any(next_quality["accepted_rows"].get(k, 0) < n
                   for k, n in quality["accepted_rows"].items())
        if (next_quality.get("unavailable_sources") or next_quality.get("truncated_sources")
                or next_quality.get("read_errors") or next_quality.get("budget_exhausted")) and loss:
            files.write(rejected_name, {"as_of": at.isoformat(), "source_identity": source_id,
                        "retained": previous_digests, "reason": "INCOMPLETE_WITH_LOST_INPUTS",
                        "attempt_quality": next_quality}, immutable=True)
            del updated
            return name, _read(files, name, source_id, context, at)
        next_quality["revises"] = {"file": name, "digests": previous_digests}
        name, frozen = candidate, updated
    else:
        frozen = build(at if due is not None else None)
    if iol:
        frozen["quality"]["morning_minutes"] = due
        frozen["quality"]["stage"] = "MORNING" if due is not None else "PROVISIONAL"
    files.write(name, frozen, immutable=True)
    return name, frozen
