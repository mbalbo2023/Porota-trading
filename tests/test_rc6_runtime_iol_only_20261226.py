"""Production runtime rejects legacy/missing provider before any work."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bv_paper_runtime as runtime


class RuntimeIOLOnlyTest(unittest.TestCase):
    def test_bad_or_missing_provider_cannot_dispatch_any_role_or_open_db(self):
        roles = [[], ["--ppi-gateway-worker"], ["--iol-gateway-worker"],
                 ["--exit-reader"],
                 ["--notification-worker"], ["--candle-worker"],
                 ["--intraday-scalping-worker"], ["--caucion-cash-sweep-worker"],
                 ["--paper-operational-selector"]]
        for provider in (None, "", "PPI", "iol_rest", "REAL", " IOL_REST"):
            with self.subTest(provider=provider), patch.dict(os.environ, {}, clear=False):
                if provider is None:
                    os.environ.pop("POROTA_RC6_MARKET_PROVIDER", None)
                else:
                    os.environ["POROTA_RC6_MARKET_PROVIDER"] = provider
                with patch.object(runtime, "runtime_store", side_effect=AssertionError("SQLite writer reached")), \
                     patch.object(runtime, "database_path", side_effect=AssertionError("SQLite path reached")), \
                     patch.object(runtime, "_role_component", side_effect=AssertionError("role loaded")), \
                     patch.object(runtime.signal, "signal", side_effect=AssertionError("process initialized")):
                    for argv in roles:
                        with self.assertRaisesRegex(ValueError, "RC6_MARKET_PROVIDER_INVALID"):
                            runtime.main(argv)
                    with self.assertRaisesRegex(ValueError, "RC6_MARKET_PROVIDER_INVALID"):
                        runtime.run_reader(object(), object())
                    with self.assertRaisesRegex(ValueError, "RC6_MARKET_PROVIDER_INVALID"):
                        runtime.run_iol_gateway_worker(object(), object())

    def test_removed_analytics_flags_cannot_dispatch_even_with_current_provider(self):
        with patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}), \
             patch.object(runtime, "runtime_store", side_effect=AssertionError("SQLite writer reached")), \
             patch.object(runtime, "database_path", side_effect=AssertionError("SQLite path reached")), \
             patch.object(runtime, "_role_component", side_effect=AssertionError("role loaded")), \
             patch.object(runtime.signal, "signal", side_effect=AssertionError("process initialized")):
            for argv in (["--dynamic-shadow-worker"], ["--performance-worker"]):
                with self.subTest(argv=argv), self.assertRaisesRegex(ValueError, "Argumentos desconocidos"):
                    runtime.main(argv)

    def test_retired_gateway_flag_factory_and_worker_hard_stop_even_with_legacy_switch(self):
        class NoAccess:
            def __getattribute__(self, name):
                raise AssertionError("retired factory accessed store or stop")
        guard = NoAccess()
        with patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
                                     "POROTA_PPI_DIRECT_REST_RECOVERY": "1"}), \
             patch.object(runtime, "runtime_store", side_effect=AssertionError("SQLite writer reached")), \
             patch.object(runtime, "database_path", side_effect=AssertionError("SQLite path reached")):
            self.assertIs(runtime._startup_iol_enabled(), True)
            for op in (lambda: runtime.main(["--ppi-gateway-worker"]),
                       lambda: runtime.run_ppi_gateway_worker(guard, guard),
                       lambda: runtime._run_ppi_gateway_owned_loop(guard, guard),
                       lambda: runtime._make_ppi_gateway_owner(guard),
                       lambda: runtime.run_clock(guard, SimpleNamespace(gateway_role="ppi_gateway"), guard)):
                with self.assertRaisesRegex(ValueError, "RC6_WORKER_MARKET_PROVIDER_MISMATCH"):
                    op()

    def test_child_registration_plan_rejects_retired_role_or_hidden_argv(self):
        for commands in ({"ppi_gateway": ["old"]},
                         {"other": ["runtime", "--ppi-gateway-worker"]},
                         {"iol_gateway": ["new"], "ppi_gateway": ["old"]}):
            with self.subTest(commands=commands), self.assertRaisesRegex(
                    ValueError, "RC6_WORKER_MARKET_PROVIDER_MISMATCH"):
                runtime.ChildProcesses(commands)

    def test_health_cannot_persist_legacy_or_unverified_provider(self):
        for gateway_role in (None, "ppi_gateway", "unknown"):
            with self.subTest(gateway_role=gateway_role), self.assertRaisesRegex(
                    ValueError, "RC6_WORKER_MARKET_PROVIDER_MISMATCH"):
                runtime.publish_child_health(object(), SimpleNamespace(gateway_role=gateway_role),
                                             recorded_at="2026-12-26T12:00:00Z")

    def test_session_classification_covers_wrapped_iol_auth_errors(self):
        class Status(RuntimeError):
            status_code = 401
        self.assertTrue(runtime._iol_auth_invalid(Status("wire")))
        outer = RuntimeError("wrapper")
        outer.__cause__ = Status("wire")
        self.assertTrue(runtime._iol_auth_invalid(outer))
        self.assertFalse(runtime._iol_auth_invalid(RuntimeError("IOL_RATE_LIMIT")))


if __name__ == "__main__":
    unittest.main()
