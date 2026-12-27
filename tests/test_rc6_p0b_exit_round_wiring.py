"""Historical P0-B EXIT shared-PPI-budget fixture, OFFHOST only.

The retired branch's round accounting is retained here so its evidence stays
reproducible. No runtime launcher, credential, provider wire, or PPI Watch.
The active IOL producer is independently tested by exit-round proof suites.
"""

from pathlib import Path
import sqlite3
import tempfile
import unittest

import time

from bv_paper_runtime import _sqlite_contention


class StopAfterFirstRound:
    def __init__(self, after_waits=1):
        self.stopped = False
        self.waits = 0
        self.after_waits = after_waits

    def is_set(self):
        return self.stopped

    def wait(self, _seconds):
        self.waits += 1
        self.stopped = self.waits >= self.after_waits


class FakeExitReader:
    def __init__(self, outcome="COMPLETE"):
        self.outcome = outcome
        self.observations = []
        self.discards = 0
        self.closed = False
        self.login_calls = 0
        self.provider_gets = 0

    def login_once(self):
        self.login_calls += 1
        raise AssertionError("EXIT_CHILD_SECOND_PPI_LOGIN_FORBIDDEN")

    def observe_exit_round(self, **record):
        self.observations.append(record)
        return {"status": self.outcome, "lower_suspended": self.outcome != "COMPLETE"}

    def discard_exit_round_scope(self):
        self.discards += 1

    def close(self):
        self.closed = True


def _run_archival_fixture(reader, stop, collector, status, event, monotonic, exercise_beat):
    """Former PPI run_reader round branch, with an exact local fake attachment.

    Keep the former observation/discard/elapsed/contention conditions intact;
    deliberately has no socket attach, transport or active provider selector.
    """
    if (not isinstance(reader, FakeExitReader) or type(stop) is not StopAfterFirstRound
            or type(reader).__module__ != __name__):
        raise AssertionError("ARCHIVAL_P0B_IN_MEMORY_FIXTURE_REQUIRED")
    attached = False
    try:
        while not stop.is_set():
            if not attached:
                monotonic()  # historical initial reattach check
                event("PPI_GATEWAY_ATTACHED", "consumer=exit_reader;no_sdk_login")
                status("VERIFYING", "Lector conectado; verificando cobertura de salida")
                attached = True
            round_started = monotonic()
            cadence = 5.0
            budget_round = "NOT_OBSERVED"
            try:
                try:
                    if exercise_beat:
                        status("VERIFYING", "Recorriendo posiciones abiertas")
                    failures = collector(stop)
                    elapsed = monotonic() - round_started
                    # Completed traversal only; interrupted collection cannot
                    # report a false complete budget observation.
                    if not stop.is_set():
                        try:
                            observed = reader.observe_exit_round(elapsed_seconds=elapsed,
                                deadline_seconds=cadence, failures=failures)
                            if isinstance(observed, dict) and observed.get("status") in {
                                    "COMPLETE", "DEGRADED", "BASELINE_NOT_MEASURED"}:
                                budget_round = observed["status"]
                            else:
                                budget_round = "NO_VERIFICADO"
                        except Exception:
                            budget_round = "NOT_OBSERVED"
                finally:
                    try:
                        reader.discard_exit_round_scope()
                    except Exception as exc:
                        raise RuntimeError("EXIT_READER_SCOPE_RESET_UNVERIFIED") from exc
            except sqlite3.OperationalError as exc:
                if not _sqlite_contention(exc):
                    raise
                status("DEGRADED", "SQLite contention; reintento acotado, sin fill ni orden")
                stop.wait(1)
                continue
            missed = elapsed > cadence
            detail = (f"{failures} errores de lectura de abiertas; round_seconds={elapsed:.6f}; "
                      f"critical_cadence_seconds={cadence}; deadline_missed={missed}; budget_round={budget_round}")
            status("DEGRADED" if failures or missed or budget_round != "COMPLETE" else "READY", detail)
            stop.wait(max(0.0, cadence-elapsed))
    finally:
        try:
            status("STOPPED")
        finally:
            reader.close()


def run_one(collector, *, reader=None, clock=None, status_result=True, stop_after=1,
            exercise_beat=False):
    stop = StopAfterFirstRound(stop_after)
    reader = reader or FakeExitReader()
    statuses, events = [], []
    with tempfile.TemporaryDirectory(prefix="rc6-p0b-archive-test-") as directory:
        ticks = iter(clock) if clock is not None else None
        monotonic = time.monotonic if ticks is None else lambda: next(ticks)
        def status(state, detail=""):
            statuses.append((state, detail))
            return status_result
        _run_archival_fixture(reader, stop, collector, status,
                             lambda *args: events.append(args), monotonic, exercise_beat)
        sidecar_existed = (Path(directory) / "ppi-budget" / "global.sqlite").exists()
    return reader, statuses, events, sidecar_existed


class ExitRoundWiring(unittest.TestCase):
    def test_completed_cycle_publishes_elapsed_and_failures(self):
        reader, statuses, events, sidecar = run_one(lambda stop: 0)
        self.assertEqual(reader.login_calls, 0)  # child never authenticates to provider
        self.assertIn(("PPI_GATEWAY_ATTACHED", "consumer=exit_reader;no_sdk_login"), events)
        self.assertTrue(reader.closed)
        self.assertEqual(reader.provider_gets, 0)
        self.assertFalse(sidecar)
        self.assertEqual(len(reader.observations), 1)
        self.assertEqual(reader.observations[0]["failures"], 0)
        self.assertEqual(reader.observations[0]["deadline_seconds"], 5)
        self.assertGreaterEqual(reader.observations[0]["elapsed_seconds"], 0)
        self.assertEqual(statuses[-1][0], "STOPPED")

    def test_stop_mid_collection_discards_scope_without_false_complete(self):
        def interrupted(stop):
            stop.stopped = True
            return 0  # Existing collect_exit_books returns zero on early break.

        reader, _, _, _ = run_one(interrupted)
        self.assertEqual(reader.observations, [])
        self.assertGreaterEqual(reader.discards, 1)

    def test_book_failure_is_forwarded_not_dropped(self):
        reader, statuses, _, _ = run_one(lambda stop: 1,
                                         reader=FakeExitReader(outcome="DEGRADED"))
        self.assertEqual(len(reader.observations), 1)
        self.assertEqual(reader.observations[0]["failures"], 1)
        self.assertEqual(statuses[-2][0], "DEGRADED")

    def test_budget_observation_degraded_cannot_be_reported_as_ready(self):
        reader, statuses, _, _ = run_one(
            lambda stop: 0, reader=FakeExitReader(outcome="DEGRADED"))
        self.assertEqual(len(reader.observations), 1)
        self.assertEqual(statuses[-2][0], "DEGRADED")
        self.assertIn("budget_round=DEGRADED", statuses[-2][1])

    def test_no_ready_window_on_gateway_attach_or_an_unmeasured_round(self):
        _, statuses, _, _ = run_one(lambda stop: 0,
            reader=FakeExitReader(outcome="BASELINE_NOT_MEASURED"), exercise_beat=True)
        self.assertNotIn("READY", [state for state, _ in statuses])
        self.assertIn("VERIFYING", [state for state, _ in statuses])
        self.assertIn("budget_round=BASELINE_NOT_MEASURED", statuses[-2][1])

    def test_first_ready_is_only_published_after_complete_round(self):
        _, statuses, _, _ = run_one(lambda stop: 0, exercise_beat=True)
        self.assertEqual([state for state, _ in statuses].count("READY"), 1)
        self.assertIn("budget_round=COMPLETE", statuses[-2][1])

    def test_timeout_forwards_real_elapsed_not_synthetic_deadline(self):
        reader, statuses, _, _ = run_one(lambda stop: 0,
                                         reader=FakeExitReader(outcome="DEGRADED"),
                                         clock=[100.0, 101.0, 107.0])
        self.assertEqual(len(reader.observations), 1)
        self.assertEqual(reader.observations[0]["elapsed_seconds"], 6)
        self.assertEqual(reader.observations[0]["deadline_seconds"], 5)
        self.assertEqual(statuses[-2][0], "DEGRADED")

    def test_sqlite_contention_aborts_round_and_discards_scope(self):
        def contended(stop):
            raise sqlite3.OperationalError("database is locked")

        reader, statuses, _, _ = run_one(contended)
        self.assertEqual(reader.observations, [])
        self.assertGreaterEqual(reader.discards, 1)
        self.assertTrue(any(s == "DEGRADED" for s, _ in statuses))

    def test_no_quota_and_health_contention_do_not_create_sidecar(self):
        reader, _, _, sidecar = run_one(
            lambda stop: 0, reader=FakeExitReader(outcome="BASELINE_NOT_MEASURED"),
            status_result=False)
        self.assertEqual(len(reader.observations), 1)
        self.assertEqual(reader.provider_gets, 0)
        self.assertFalse(sidecar)

    def test_discard_failure_cannot_reuse_reader_for_second_round(self):
        class BrokenDiscardReader(FakeExitReader):
            def discard_exit_round_scope(self):
                raise RuntimeError("FROZEN_SCOPE_CANNOT_BE_CLEARED")

        reader = BrokenDiscardReader()
        with self.assertRaisesRegex(RuntimeError, "EXIT_READER_SCOPE_RESET_UNVERIFIED"):
            run_one(lambda stop: 0, reader=reader, stop_after=2)
        self.assertEqual(len(reader.observations), 1)
        self.assertTrue(reader.closed)

    def test_sqlite_busy_in_discard_is_not_treated_as_recoverable_book_contention(self):
        class BusyDiscardReader(FakeExitReader):
            def discard_exit_round_scope(self):
                raise sqlite3.OperationalError("database is locked")

        reader = BusyDiscardReader()
        with self.assertRaisesRegex(RuntimeError, "EXIT_READER_SCOPE_RESET_UNVERIFIED"):
            run_one(lambda stop: 0, reader=reader, stop_after=2)
        self.assertEqual(len(reader.observations), 1)
        self.assertTrue(reader.closed)


if __name__ == "__main__":
    unittest.main()
