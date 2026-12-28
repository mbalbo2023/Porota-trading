"""Role dispatch must not load other workers' transports or trading classes."""
from pathlib import Path
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class RuntimeRoleImportsTest(unittest.TestCase):
    def test_local_roles_start_without_importing_transport_or_trading_classes(self):
        # Fresh interpreters: pytest may already have loaded these modules in
        # its own process, concealing an accidental eager import regression.
        # Use the actual role module and stop before its first operational cut.
        code = r'''
import importlib.abc
import os
from pathlib import Path
import re
import sys

denied = frozenset({
    "be_paper_engine", "bm_exit_supervisor", "bq_exit_policy",
    "rc6_iol_market_gateway", "iol_rest_readonly_rc6",
    "rc6_iol_trade_stream", "rc6_ppi_shared_feed", "rc6_performance.capture", "rc6_shadow_runtime",
})
class RoleImportGuard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + ".") for name in denied):
            raise AssertionError(f"Unrelated startup dependency: {fullname}")
sys.meta_path.insert(0, RoleImportGuard())
import bv_paper_runtime as runtime
role, provider = sys.argv[1:]
os.environ["POROTA_RC6_MARKET_PROVIDER"] = provider
os.environ["POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE"] = "1"
source = Path(os.environ["PAPER_V17_DB_PATH"])
def no_writer(*args, **kwargs):
    raise AssertionError("Local role constructed a trading store")
runtime.runtime_store = no_writer
calls = []
def observe(path, stop, *, clock_fn, **kwargs):
    assert Path(path) == source and not stop.is_set()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}\+00:00", clock_fn())
    calls.append(kwargs)
import rc6_paper_operational_selector as worker
worker.run_worker = observe
if role == "--paper-operational-selector":
    assert runtime.main([role]) == 0 and calls == [{}]
else:
    try:
        runtime.main([role])
    except ValueError as exc:
        assert "Argumentos desconocidos" in str(exc)
    else:
        raise AssertionError("Retired role started")
    assert not calls
assert not source.exists()
assert denied.isdisjoint(sys.modules)
'''
        for role, provider in (("--dynamic-shadow-worker", "IOL_REST"),
                               ("--performance-worker", "IOL_REST"),
                               ("--paper-operational-selector", "IOL_REST")):
            with self.subTest(role=role, provider=provider), TemporaryDirectory() as tmp:
                env = dict(os.environ, PAPER_V17_DB_PATH=str(Path(tmp) / "observer.db"))
                result = subprocess.run([sys.executable, "-c", code, role, provider],
                                        cwd=ROOT, env=env, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_startup_provider_selector_rejects_retired_capture_authority(self):
        import bv_paper_runtime as runtime
        from rc6_iol_market_gateway import iol_primary_enabled, PROFILE_ENV
        retired_capture_env = "POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE"

        for profile in (None, "PPI", "IOL_REST", "", "iol_rest", "REAL"):
            with self.subTest(profile=profile), patch.dict(os.environ, {}, clear=False):
                if profile is None:
                    os.environ.pop(PROFILE_ENV, None)
                else:
                    os.environ[PROFILE_ENV] = profile
                if profile == "IOL_REST":
                    self.assertEqual(runtime._startup_iol_enabled(), iol_primary_enabled())
                    for value in (None, "0", "1", "true", " 1"):
                        if value is None:
                            os.environ.pop(retired_capture_env, None)
                        else:
                            os.environ[retired_capture_env] = value
                        self.assertTrue(runtime._startup_iol_enabled())
                        self.assertFalse(hasattr(runtime, "_performance_enabled"))
                        with self.assertRaisesRegex(ValueError, "Argumentos desconocidos"):
                            runtime.main(["--performance-worker"])
                else:
                    # Historical pure selector is not runtime admission. Its
                    # old PPI/offline profile remains usable by archival tests.
                    with self.assertRaisesRegex(ValueError, "RC6_MARKET_PROVIDER_INVALID"):
                        runtime._startup_iol_enabled()
                    if profile in (None, "PPI"):
                        self.assertFalse(iol_primary_enabled())
                    else:
                        with self.assertRaisesRegex(ValueError, "RC6_MARKET_PROVIDER_INVALID"):
                            iol_primary_enabled()

    def test_role_dispatch_preserves_fail_closed_guards(self):
        import bv_paper_runtime as runtime
        for provider, role, capture, error in (
            ("BAD", "--paper-operational-selector", "0", "RC6_MARKET_PROVIDER_INVALID"),
            ("BAD", "--dynamic-shadow-worker", "0", "Argumentos desconocidos"),
            ("PPI", "--iol-gateway-worker", "0", "RC6_MARKET_PROVIDER_INVALID"),
            ("IOL_REST", "--ppi-gateway-worker", "0", "RC6_WORKER_MARKET_PROVIDER_MISMATCH"),
            ("PPI", "--paper-operational-selector", "0", "RC6_MARKET_PROVIDER_INVALID"),
            ("IOL_REST", "--performance-worker", "0", "Argumentos desconocidos"),
            ("PPI", "--performance-worker", "1", "Argumentos desconocidos"),
        ):
            with self.subTest(provider=provider, role=role), patch.dict(os.environ, {
                    "POROTA_RC6_MARKET_PROVIDER": provider,
                    "POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE": capture}), \
                    patch.object(runtime.signal, "signal"), \
                    patch.object(runtime, "runtime_store", side_effect=AssertionError("Writer reached")):
                with self.assertRaisesRegex(ValueError, error):
                    runtime.main([role])

    def test_lazy_role_classes_remain_the_original_exports(self):
        import bv_paper_runtime as runtime
        from be_paper_engine import PaperBroker, PaperStore
        from bm_exit_supervisor import PositionExitSupervisor
        from bq_exit_policy import PaperSessionPolicy

        for original in (PaperBroker, PaperStore, PositionExitSupervisor, PaperSessionPolicy):
            self.assertIs(getattr(runtime, original.__name__), original)
            self.assertIs(runtime._role_component(original.__name__), original)
        with patch.object(runtime, "PositionExitSupervisor", object()) as override:
            self.assertIs(runtime._role_component("PositionExitSupervisor"), override)


if __name__ == "__main__":
    unittest.main()
