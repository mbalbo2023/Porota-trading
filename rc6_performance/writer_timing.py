"""Bounded journal evidence for existing explicit SQLite writer scopes.

The caller enters this context *outside* its existing connection context.
No database operation, retry, clock used for PAPER policy, or transaction
boundary is changed. A reported hold scope ends after the connection context
returns; early commits/rollbacks may release the actual lock before this end.
"""
from datetime import datetime, timezone
import json
import sys
from time import monotonic_ns

STAGES = frozenset(("EQUITY_MARK", "DAILY_RISK", "PORTFOLIO_CAPACITY_PREVIEW",
                    "SPOT_BUY_LOCKED"))
THRESHOLD_NS = 500_000_000

def _utc():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")

def _emit(receipt):
    print(json.dumps(receipt, separators=(",", ":"), allow_nan=False),
          file=sys.stderr, flush=True)

class WriterTiming:
    def __init__(self, stage):
        if stage not in STAGES:
            raise ValueError("WRITER_TIMING_UNKNOWN_STAGE")
        self.stage = stage
        self.begin_ns = self.acquired_ns = None
        self.begin_utc = self.acquired_utc = None

    def __enter__(self):
        return self

    def before_begin(self):
        try:
            self.begin_utc = _utc()
            self.begin_ns = monotonic_ns()
        except Exception:
            self.begin_ns = None

    def acquired(self):
        try:
            self.acquired_ns = monotonic_ns()
            self.acquired_utc = _utc()
        except Exception:
            self.begin_ns = None

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.begin_ns is None:
                return False
            end_ns = monotonic_ns()
            begin_end = self.acquired_ns if self.acquired_ns is not None else end_ns
            waiting = max(0, begin_end - self.begin_ns)
            held = None if self.acquired_ns is None else max(0, end_ns - self.acquired_ns)
            # One line only per slow scope, after nested SQLite context exits.
            if max(waiting, held or 0) >= THRESHOLD_NS:
                _emit({"event": "PAPER_SQLITE_WRITER_SCOPE_SLOW_V1",
                       "stage": self.stage, "begin_utc": self.begin_utc,
                       "acquired_utc": self.acquired_utc, "scope_end_utc": _utc(),
                       "begin_wait_us": waiting // 1000,
                       "post_acquire_scope_us": None if held is None else held // 1000,
                       "scope_returned": exc_type is None})
        except Exception:
            # Diagnostic failures can't undo a commit or replace a PAPER error.
            pass
        return False
