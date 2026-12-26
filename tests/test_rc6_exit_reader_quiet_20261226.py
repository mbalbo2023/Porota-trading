"""No provider access: calendar-gated EXIT reader transition receipts."""
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch


class Stop:
    def __init__(self, cycles):
        self.cycles = cycles
        self.waits = []

    def is_set(self):
        return len(self.waits) >= self.cycles

    def wait(self, seconds):
        self.waits.append(seconds)
        return self.is_set()


class TestExitQuiet(unittest.TestCase):
    def test_closed_reader_uses_one_transition_no_engine_or_gateway_start(self):
        import bv_paper_runtime as runtime
        stop = Stop(4)
        writes = []
        def writer(_store, state, detail=""):
            writes.append((state, detail))
            return True
        def forbidden():
            raise AssertionError("engine must not start closed")
        with patch.dict("os.environ", {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
                                       "POROTA_RUNTIME_SCHEMA_READY": "1"}), \
             patch.object(runtime, "_reader_status_write", side_effect=writer), \
             patch.object(runtime, "_role_component", side_effect=AssertionError("no broker imports")):
            runtime.run_reader(SimpleNamespace(path="/isolated/not-opened.db"), stop,
                               phase_fn=lambda: "CLOSED", store_factory=forbidden)
        self.assertEqual([x[0] for x in writes], ["WAITING_MARKET", "STOPPED"])
        self.assertEqual(stop.waits, [60, 60, 60, 60])

    def test_closed_status_contention_retries_only_until_success(self):
        import bv_paper_runtime as runtime
        stop = Stop(4)
        writes = []
        def writer(_store, state, detail=""):
            writes.append(state)
            return len(writes) > 1
        with patch.dict("os.environ", {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
                                       "POROTA_RUNTIME_SCHEMA_READY": "1"}), \
             patch.object(runtime, "_reader_status_write", side_effect=writer):
            runtime.run_reader(SimpleNamespace(path="/isolated/not-opened.db"), stop,
                               phase_fn=lambda: "CLOSED", store_factory=lambda: None)
        self.assertEqual(writes, ["WAITING_MARKET", "WAITING_MARKET", "STOPPED"])

    def test_preopen_to_open_to_closed_keeps_readiness_and_releases_reader(self):
        import bv_paper_runtime as runtime
        import rc6_iol_market_gateway as gateway
        import rc6_fixed_income_sale_witness as witness
        stop = Stop(5)
        phases = ["CLOSED", "PREOPEN", "OPEN", "CLOSED", "CLOSED"]
        writes, events, opens, closes, rounds = [], [], [], [], []
        active = SimpleNamespace(path="/isolated/active.db",event=lambda *args: events.append(args))
        reader = SimpleNamespace(close=lambda: closes.append(True))
        def factory():
            opens.append(True)
            return active
        def collect(obj, store, policy, at, stop, **kw):
            self.assertIs(obj, reader)
            self.assertIs(store, active)
            rounds.append(True)
            return "READY", "isolated IDLE_NO_OPEN_POSITIONS proof fixture", 0
        with patch.dict("os.environ", {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
                                       "POROTA_RUNTIME_SCHEMA_READY": "1"}), \
             patch.object(runtime, "_reader_status_write", side_effect=lambda st,s,d="": writes.append(s) or True), \
             patch.object(runtime, "_role_component", return_value=lambda: object()), \
             patch.object(runtime, "_collect_iol_exit_round", side_effect=collect), \
             patch.object(runtime, "_release_quiet_heap", return_value=None), \
             patch.object(gateway, "connect_iol_gateway_reader", return_value=reader), \
             patch.object(witness, "exit_reader_witness_from_environment", return_value=None):
            runtime.run_reader(SimpleNamespace(path=active.path), stop, phase_fn=lambda:phases[len(stop.waits)],
                               store_factory=factory)
        self.assertEqual(opens, [True])
        self.assertEqual(closes, [True])
        self.assertEqual(rounds, [True])
        self.assertEqual(writes, ["WAITING_MARKET","WAITING_MARKET","VERIFYING","READY","WAITING_MARKET","STOPPED"])
        self.assertEqual(stop.waits[0:2], [60, 5])
        self.assertEqual(stop.waits[-2:], [60, 60])

    def test_dashboard_closed_status_does_not_forge_fresh_heartbeat(self):
        from rc6_trader_dashboard.projection import Projection
        class Store:
            now=datetime(2026,12,26,16,0,tzinfo=timezone.utc)
            def one(self, table):
                return {"state":"WAITING_MARKET","heartbeat_at":"2026-12-24T21:00:00+00:00","detail":"transition"}
        row=Projection(Store()).worker_status("paper_exit_reader_state","Lector de salidas")
        self.assertEqual(row["state"],"WAITING_MARKET")
        self.assertEqual(row["freshness"],"STALE")
        self.assertIn("no acredita",row["reason"])
