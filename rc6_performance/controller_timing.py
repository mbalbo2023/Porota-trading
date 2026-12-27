"""Low-overhead stage receipts for the existing PAPER controller thread.

Timings never participate in an admission or exit decision. There is no
database sampling, additional polling loop, or monetary/instrument payload.
"""
from contextlib import contextmanager
import json
import sys
from time import perf_counter_ns, thread_time_ns


class ControllerTiming:
    def __init__(self):
        self.stages = {}

    @contextmanager
    def stage(self, name):
        start = perf_counter_ns(), thread_time_ns()
        try:
            yield
        finally:
            wall = max(0, perf_counter_ns() - start[0])
            cpu = max(0, thread_time_ns() - start[1])
            self.stages[name] = {"wall_us": wall // 1000, "thread_cpu_us": cpu // 1000}

    def snapshot(self):
        return {name: dict(timing) for name, timing in self.stages.items()}


def emit_controller_timing(at, controller, supervisor):
    # One sample per minute, called only by the actual controller. Failure
    # cannot veto an exit or override a previously published heartbeat.
    try:
        print(json.dumps({"event": "PAPER_CONTROLLER_STAGE_TIMING_V1",
                          "observed_at": at,
                          "controller": controller.snapshot(),
                          "supervisor": supervisor},
                         separators=(",", ":"), allow_nan=False),
              file=sys.stderr, flush=True)
    except Exception:
        pass
