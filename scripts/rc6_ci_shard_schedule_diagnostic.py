"""Optional, bounded, in-memory wall-time observation. Not CI authority.

No files, raw test identities, subprocess output, absolute timestamps, host
probes, test results or runtime telemetry. A missing/invalid measurement
suppresses this diagnostic; it cannot affect the governed verdict.
"""
from __future__ import annotations

import threading
import time

SCHEMA = "rc6.ci.shard-schedule-diagnostic.v1"
SCHEDULERS = frozenset({"DYNAMIC_FIFO", "FIXED_STRIDE"})
MAX_NS = 3_600_000_000_000  # Existing 3600s hosted proof bound.


class ShardScheduleDiagnostic:
    def __init__(self, shard_count, lane_count, *, scheduler, clock_ns=time.monotonic_ns):
        self.shard_count, self.lane_count = shard_count, lane_count
        self.scheduler, self.clock_ns = scheduler, clock_ns
        self.lock = threading.Lock()
        self.claims, self.ends = {}, {}
        self.origin = self.dispatch_started = self.joined = None
        self.valid = (type(shard_count) is int and type(lane_count) is int and
                      2 <= lane_count <= shard_count <= 16 and
                      lane_count in (2, 4) and scheduler in SCHEDULERS)
        if self.valid:
            self.origin = self._now()

    def _now(self):
        try:
            value = self.clock_ns()
            if type(value) is not int or value < 0:
                raise ValueError("invalid clock")
            return value
        except Exception:
            self.valid = False
            return None

    def dispatch(self):
        with self.lock:
            if self.valid:
                self.dispatch_started = self._now()

    def claimed(self, index, lane):
        with self.lock:
            if not self.valid:
                return
            if (self.dispatch_started is None or index in self.claims or
                    type(index) is not int or not 0 <= index < self.shard_count or
                    type(lane) is not int or not 0 <= lane < self.lane_count):
                self.valid = False
                return
            self.claims[index] = (lane, self._now())

    def returned(self, index):
        with self.lock:
            if not self.valid:
                return
            if index not in self.claims or index in self.ends:
                self.valid = False
                return
            self.ends[index] = self._now()

    def join(self):
        with self.lock:
            if self.valid:
                self.joined = self._now()

    def report(self):
        """Produce only complete, well-ordered observations; never a verdict."""
        with self.lock:
            if (not self.valid or None in (self.origin, self.dispatch_started, self.joined) or
                    set(self.claims) != set(range(self.shard_count)) or
                    set(self.ends) != set(range(self.shard_count)) or
                    not 0 <= self.joined - self.origin <= MAX_NS or
                    not self.origin <= self.dispatch_started <= self.joined):
                return None
            intervals, per_lane = [], [[] for _ in range(self.lane_count)]
            for index in range(self.shard_count):
                lane, start = self.claims[index]
                end = self.ends[index]
                if not self.dispatch_started <= start <= end <= self.joined:
                    return None
                per_lane[lane].append((start, end))
                intervals.append({
                    "shard_index": index, "lane": lane,
                    "queue_wait_ms": (start - self.dispatch_started) // 1_000_000,
                    "returned_after_dispatch_ms": (end - self.dispatch_started) // 1_000_000,
                    "wall_elapsed_ms": (end - start) // 1_000_000,
                })
            last_claimed = max(start for _, start in self.claims.values())
            last_returned = max(self.ends.values())
            lanes = []
            for lane, values in enumerate(per_lane):
                values.sort()
                if any(left[1] > right[0] for left, right in zip(values, values[1:])):
                    return None
                busy = sum(end - start for start, end in values)
                last = values[-1][1] if values else self.dispatch_started
                lanes.append({
                    "lane": lane, "shards": len(values),
                    "busy_wall_ms": busy // 1_000_000,
                    "idle_until_last_return_ms": (last_returned - last) // 1_000_000,
                })
            ms = lambda value: value // 1_000_000
            return {
                "schema": SCHEMA, "scope": "OFFHOST_DIAGNOSTIC_ONLY",
                "scheduler": self.scheduler, "shard_count": self.shard_count, "lane_count": self.lane_count,
                "worker_setup_ms": ms(self.dispatch_started - self.origin),
                "dispatch_wall_ms": ms(self.joined - self.dispatch_started),
                "queue_exhausted_after_ms": ms(last_claimed - self.dispatch_started),
                "critical_tail_ms": ms(last_returned - last_claimed),
                "last_return_after_dispatch_ms": ms(last_returned - self.dispatch_started),
                "post_return_join_ms": ms(self.joined - last_returned),
                "lanes": lanes, "shards": intervals,
                "automatic_go": False, "release_authority": False, "runtime_authority": False,
            }


def observe(diagnostic, operation, *args):
    """Measurement failures never hold or advance the exact proof."""
    if diagnostic is not None:
        try:
            return getattr(diagnostic, operation)(*args)
        except Exception:
            return None
    return None


def publish(diagnostic, sink):
    """Invoke an opt-in local sink only with a complete, sanitized result."""
    report = observe(diagnostic, "report")
    if report is not None and callable(sink):
        try:
            sink(report)
        except Exception:
            pass

# The two adapters relay only this terminal diagnostic. They do not use it to
# decide source, code, SDK, native, OOM, or functional quorum.
PREFIX = "RC6_SHARD_SCHEDULE_DIAGNOSTIC="
UNVERIFIED = "RC6_SHARD_SCHEDULE_DIAGNOSTIC_UNVERIFIED|scope=OFFHOST_DIAGNOSTIC_ONLY|automatic_go=NO"
MAX_LINE_BYTES = 8192
MAX_CAPTURE_BYTES = 65536
MAX_MS = MAX_NS // 1_000_000


def _integer(value, low=0, high=MAX_MS):
    return type(value) is int and low <= value <= high


def validate_report(report, *, expected_lanes, expected_shards=16, expected_scheduler="DYNAMIC_FIFO"):
    """Return the complete allowlisted document, or None; never raw text."""
    top = {
        "schema", "scope", "scheduler", "shard_count", "lane_count",
        "worker_setup_ms", "dispatch_wall_ms", "queue_exhausted_after_ms",
        "critical_tail_ms", "last_return_after_dispatch_ms", "post_return_join_ms",
        "lanes", "shards", "automatic_go", "release_authority", "runtime_authority",
    }
    clocks = {"worker_setup_ms", "dispatch_wall_ms", "queue_exhausted_after_ms",
              "critical_tail_ms", "last_return_after_dispatch_ms", "post_return_join_ms"}
    shard_keys = {"shard_index", "lane", "queue_wait_ms", "returned_after_dispatch_ms", "wall_elapsed_ms"}
    lane_keys = {"lane", "shards", "busy_wall_ms", "idle_until_last_return_ms"}
    try:
        if (type(report) is not dict or set(report) != top or report["schema"] != SCHEMA
                or report["scope"] != "OFFHOST_DIAGNOSTIC_ONLY"
                or type(report["scheduler"]) is not str or report["scheduler"] not in SCHEDULERS
                or report["scheduler"] != expected_scheduler
                or any(report[key] is not False for key in ("automatic_go", "release_authority", "runtime_authority"))
                or not _integer(expected_shards, 2, 16) or expected_lanes not in (2, 4)
                or not _integer(report["shard_count"], 2, 16) or report["shard_count"] != expected_shards
                or not _integer(report["lane_count"], 2, 4) or report["lane_count"] != expected_lanes
                or not all(_integer(report[key]) for key in clocks)
                or type(report["shards"]) is not list or len(report["shards"]) != expected_shards
                or type(report["lanes"]) is not list or len(report["lanes"]) != expected_lanes):
            return None
        dispatch = report["dispatch_wall_ms"]
        if report["worker_setup_ms"] + dispatch > MAX_MS:
            return None
        by_lane = [[] for _ in range(expected_lanes)]
        for index, row in enumerate(report["shards"]):
            if (type(row) is not dict or set(row) != shard_keys
                    or not _integer(row["shard_index"], 0, expected_shards-1) or row["shard_index"] != index
                    or not _integer(row["lane"], 0, expected_lanes-1)
                    or not all(_integer(row[k], 0, dispatch) for k in ("queue_wait_ms", "returned_after_dispatch_ms", "wall_elapsed_ms"))):
                return None
            start, end, wall = row["queue_wait_ms"], row["returned_after_dispatch_ms"], row["wall_elapsed_ms"]
            if end < start or not 0 <= end-start-wall <= 1:
                return None  # independent floor-to-ms conversion
            by_lane[row["lane"]].append((start, end, wall))
        last_start = max(row["queue_wait_ms"] for row in report["shards"])
        last_end = max(row["returned_after_dispatch_ms"] for row in report["shards"])
        if (report["queue_exhausted_after_ms"] != last_start
                or report["last_return_after_dispatch_ms"] != last_end
                or not 0 <= last_end-last_start-report["critical_tail_ms"] <= 1
                or not 0 <= dispatch-last_end-report["post_return_join_ms"] <= 1):
            return None
        for lane, row in enumerate(report["lanes"]):
            intervals = sorted(by_lane[lane])
            if (type(row) is not dict or set(row) != lane_keys
                    or not _integer(row["lane"], 0, expected_lanes-1) or row["lane"] != lane
                    or not _integer(row["shards"], 0, expected_shards) or row["shards"] != len(intervals)
                    or not _integer(row["busy_wall_ms"], 0, dispatch)
                    or not _integer(row["idle_until_last_return_ms"], 0, dispatch)
                    or any(left[1] > right[0] for left, right in zip(intervals, intervals[1:]))):
                return None
            sum_floor = sum(wall for _, _, wall in intervals)
            last = intervals[-1][1] if intervals else 0
            if (not 0 <= row["busy_wall_ms"]-sum_floor <= len(intervals)
                    or not 0 <= last_end-last-row["idle_until_last_return_ms"] <= 1):
                return None
        return report
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        return None


def _strict_json(text):
    import json

    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result

    return json.loads(text, object_pairs_hook=no_duplicates)


def parse_line(line, *, expected_lanes, expected_shards=16):
    try:
        if (type(line) is not str or len(line.encode("utf-8")) > MAX_LINE_BYTES
                or not line.startswith(PREFIX) or "\n" in line or "\r" in line):
            return None
        report = _strict_json(line[len(PREFIX):])
        return validate_report(report, expected_lanes=expected_lanes, expected_shards=expected_shards)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None


def parse_source_capture(captured, *, expected_lanes):
    """A GREEN source child may emit exactly one typed diagnostic line."""
    if type(captured) is not str or len(captured) > MAX_LINE_BYTES:
        return None
    lines = captured.splitlines()
    if len(lines) != 1:
        return None
    return parse_line(lines[0], expected_lanes=expected_lanes)


def emit_report(report, *, expected_lanes, stream=None):
    """Always non-authorizing; malformed/absent timing is NO_VERIFICADO."""
    import json
    import sys
    try:
        observed = validate_report(report, expected_lanes=expected_lanes)
        line = (PREFIX + json.dumps(observed, sort_keys=True, separators=(",", ":"))
                if observed is not None else UNVERIFIED)
        print(line, file=sys.stderr if stream is None else stream)
    except Exception:
        # Console/measurement availability never changes the canonical result.
        pass


def parse_image_capture(captured, receipt_text, *, source_sha, source_tree, image_id):
    """Accept one typed line followed by the exact canonical printed receipt.

    Any extra, absent, oversized or duplicate line is unverified. Receipt
    comparison is identity/custody filtering for diagnostics only; the
    existing independent outer workflow gates remain mandatory.
    """
    import re
    try:
        if (type(captured) is not str or type(receipt_text) is not str
                or len(captured.encode("utf-8")) > MAX_CAPTURE_BYTES
                or len(receipt_text.encode("utf-8")) > MAX_CAPTURE_BYTES
                or not re.fullmatch(r"[0-9a-f]{40}", source_sha)
                or not re.fullmatch(r"[0-9a-f]{40}", source_tree)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)):
            return None
        lines, receipt_lines = captured.splitlines(), receipt_text.splitlines()
        if len(lines) != 2 or len(receipt_lines) != 1 or lines[1] != receipt_lines[0]:
            return None
        actual, expected = _strict_json(lines[1]), _strict_json(receipt_lines[0])
        if (type(expected) is not dict or actual != expected
                or expected.get("schema") != "porota.code-tests.v1"
                or expected.get("status") != "PASS"
                or expected.get("runner_mode") != "GOVERNED_EXACT_PRIVATE_SHARDS"
                or expected.get("worker_isolation") != "PRIVATE_CHECKOUT_PER_WORKER"
                or expected.get("cgroup_oom_status") != "NO_OOM_KILL_EVENT_OBSERVED"
                or not _integer(expected.get("cgroup_oom_kill_delta"), 0, 0)
                or not _integer(expected.get("execution_workers"), 2, 2)
                or not _integer(expected.get("shards"), 16, 16)
                or not _integer(expected.get("executed"), 16, 100_000)
                or expected.get("collected") != expected["executed"]
                or any(not _integer(expected.get(k), 0, 0) for k in ("failed", "errors", "skipped"))
                or any(expected.get(k) != v for k, v in (("source_sha", source_sha), ("source_tree", source_tree), ("image_id", image_id)))):
            return None
        return parse_line(lines[0], expected_lanes=2)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return None


def _read_private_capture(path):
    import os
    import stat
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_CAPTURE_BYTES:
                return ""
            raw = stream.read(MAX_CAPTURE_BYTES+1)
            after = os.fstat(stream.fileno())
            if (len(raw) != info.st_size or
                    (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) !=
                    (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)):
                return ""
            return raw.decode("utf-8")
    except (OSError, ValueError, UnicodeError):
        return ""


def main(argv=None):
    """Future reviewed workflow adapter; intentionally has no gate authority."""
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="Observe one sanitized terminal code-test timing")
    parser.add_argument("--extract-image-log", required=True)
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args(argv)
    report = parse_image_capture(_read_private_capture(args.extract_image_log),
                                 _read_private_capture(args.receipt),
                                 source_sha=args.source_sha, source_tree=args.source_tree, image_id=args.image_id)
    emit_report(report, expected_lanes=2, stream=sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
