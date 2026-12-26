"""One immutable preopen per attempted morning checkpoint.

The previous close is a market-data boundary, not the time when we know
the daily bar. Keep the first cut for audit. Recheck incomplete IOL reads
only on the existing morning milestones. Both the worker and live selector
use the same locked evidence directory. Never rebuild during OPEN.
"""
from datetime import timedelta
import hashlib
import os
import stat
import sys

from rc6_dynamic_universe.common import stamp
from .persistence import FrozenJSONDict, streamed_digest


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


# At most one validated immutable OPEN input, including the decoded graph.
# A miss still uses the original bounded compact reader; a large or unfamiliar
# graph never receives a cache entry. The budget is independent of catalog
# size and is not an authority, freshness or selection threshold.
_OPEN_CACHE_BYTES = 32 * 1024**2
_OPEN_CACHE_NODES = 250_000


def _cache_fits(value):
    pending = [value]
    seen = set()
    charged = 0
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        charged += sys.getsizeof(item)
        if len(seen) > _OPEN_CACHE_NODES or charged > _OPEN_CACHE_BYTES:
            return False
        if isinstance(item, dict):
            if len(pending) + 2 * len(item) > _OPEN_CACHE_NODES:
                return False
            pending.extend(item)
            pending.extend(item.values())
            if type(item) is FrozenJSONDict:
                pending.append(item._canonical_json)
        elif isinstance(item, (list, tuple)):
            if len(pending) + len(item) > _OPEN_CACHE_NODES:
                return False
            pending.extend(item)
        elif item is not None and type(item) not in (str, int, float, bool):
            return False
    return True


class OpenFreezeCache:
    """Private PAPER owner only; no persisted index or cross-session authority.

    Reopen and hash actual compressed bytes on every lookup under the existing
    writer lock. Metadata (mtime, inode, size) alone is not a proof. Rehash
    the live decoded values too: selected telemetry may expose a nested
    reference and a mutated in-memory value must never stand in for evidence.
    Clock, ledger identity, newest-revision choice and each engine's embedded
    digest are still verified by the original consumers on every cut.
    """
    def __init__(self, prepare):
        self.prepare = prepare
        self.scope = None
        self.clear()

    def clear(self):
        self.key = self.value = self.digest = self.oversized = None

    def bind(self, scope):
        if scope != self.scope:
            self.clear()
            self.scope = scope

    @staticmethod
    def _file_identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _fingerprint(self, files, name):
        if files.lock is None:
            raise ValueError("PAPER_SELECTOR_PREOPEN_LOCK_REQUIRED")
        path = files.path(name)
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, "rb") as stream:
            first = os.fstat(stream.fileno())
            if (not stat.S_ISREG(first.st_mode) or first.st_nlink != 1
                    or first.st_size > files.payload_limit):
                raise ValueError("PAPER_SELECTOR_PREOPEN_FILE_INVALID")
            hashed = hashlib.sha256()
            count = 0
            while block := stream.read(65536):
                count += len(block)
                if count > files.payload_limit:
                    raise ValueError("PAPER_SELECTOR_PREOPEN_FILE_INVALID")
                hashed.update(block)
            token = self._file_identity(first)
            if (count != first.st_size
                    or self._file_identity(os.fstat(stream.fileno())) != token
                    or self._file_identity(path.lstat()) != token):
                raise ValueError("PAPER_SELECTOR_PREOPEN_FILE_CHANGED")
        return name, token, hashed.hexdigest()

    def read(self, files, name):
        actual = self._fingerprint(files, name)
        if actual is None:
            if any(token is not None and token[0] == name
                   for token in (self.key, self.oversized)):
                self.clear()
            return None
        if self.oversized == actual:
            # A proven over-budget graph follows the old streaming read on
            # later ticks. Do not keep remeasuring, copying or hashing that
            # graph solely to try the same cache admission again.
            value = files.read(name, compact_preopen=True)
            if value is None or self._fingerprint(files, name) != actual:
                raise ValueError("PAPER_SELECTOR_PREOPEN_FILE_CHANGED")
            return value
        if self.key == actual and self.value is not None:
            try:
                unchanged = streamed_digest(self.value) == self.digest
            except (ValueError, TypeError, OverflowError):
                unchanged = False
            if unchanged:
                return self.value
            # Memory corruption or a mutable caller changed a reference:
            # discard and reread the source, never publish the altered cut.
            self.clear()
        else:
            self.clear()
        receipt = files.read(name, compact_preopen=True, with_verified_preopen_digest=True)
        if receipt is None or self._fingerprint(files, name) != actual:
            raise ValueError("PAPER_SELECTOR_PREOPEN_FILE_CHANGED")
        # EvidenceFiles has already hashed and checked the exact decoded
        # values; rehashing before private preparation read the same graph a
        # second time. Reuse that verified digest, then independently rehash
        # after the potentially mutating preparation as before.
        value, original = receipt
        self.prepare(value)
        # Sharing equal immutable decoded lists is a storage optimization,
        # never permission to lose typed distinctions (e.g. 0 vs false).
        if streamed_digest(value) != original:
            raise ValueError("PAPER_SELECTOR_PREOPEN_CANONICAL_CHANGED")
        if _cache_fits(value):
            self.key, self.value, self.digest = actual, value, original
        else:
            self.oversized = actual
        return value


def _read(files, name, source_id, context, at, cache=None):
    value = (cache.read(files, name) if cache is not None else
             files.read(name, compact_preopen=True))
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


def read_existing(files, *, source_id, context, at, iol, cache=None):
    """Verify PAPER's committed preopen without rebuilding or modifying it."""
    stem = "preopen-" + context["session"]
    name = stem + ".json.gz"
    frozen = None
    if iol:
        for minutes in reversed(MILESTONES):
            candidate = f"{stem}-t{minutes}.json.gz"
            frozen = _read(files, candidate, source_id, context, at, cache)
            if frozen is not None:
                name = candidate
                break
    if frozen is None:
        frozen = _read(files, name, source_id, context, at, cache)
    return name, frozen


def resolve(files, *, source_id, context, at, iol, build, cache=None):
    """Select the last committed revision, or build at most one eligible cut.

    The digest in the envelope is checked by EvidenceFiles before using it.
    A failed refresh that loses previously observed inputs leaves the older
    evidence intact. A small rejection receipt prevents retrying every tick.
    """
    stem = "preopen-" + context["session"]
    due = window(context, at) if iol else None
    if cache is not None and (not iol or context.get("phase") != "OPEN" or at < context["opening"]):
        raise ValueError("PAPER_SELECTOR_PREOPEN_CACHE_OUTSIDE_OPEN")
    name, frozen = read_existing(files, source_id=source_id, context=context, at=at, iol=iol,
                                cache=cache)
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
