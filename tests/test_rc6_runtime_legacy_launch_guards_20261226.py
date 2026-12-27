"""Legacy direct executable guards: no provider/DB/child initialization."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class LegacyLaunchGuardsTest(unittest.TestCase):
    def test_direct_scanner_rejects_unset_or_retired_profile_before_dependencies(self):
        for profile in (None, "PPI", "", "iol_rest"):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                db = Path(tmp) / "must-not-exist.db"
                env = dict(os.environ, PAPER_V17_DB_PATH=str(db), POROTA_PPI_DIRECT_REST_RECOVERY="1")
                if profile is None:
                    env.pop("POROTA_RC6_MARKET_PROVIDER", None)
                else:
                    env["POROTA_RC6_MARKET_PROVIDER"] = profile
                result = subprocess.run([sys.executable, str(ROOT / "bf_production_paper_observer.py")],
                                        cwd=tmp, env=env, capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RC6_MARKET_PROVIDER_INVALID", result.stderr)
                self.assertFalse(db.exists())
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_direct_dashboard_requires_managed_iol_profile(self):
        for profile in (None, "PPI", ""):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                env = dict(os.environ, PAPER_V17_DB_PATH=str(Path(tmp) / "db"))
                if profile is None:
                    env.pop("POROTA_RC6_MARKET_PROVIDER", None)
                else:
                    env["POROTA_RC6_MARKET_PROVIDER"] = profile
                result = subprocess.run([sys.executable, str(ROOT / "o_dashboard.py")], cwd=tmp, env=env,
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RC6_MARKET_PROVIDER_INVALID", result.stderr)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_old_image_entrypoint_and_real_motor_cannot_launch_with_any_profile(self):
        for filename, reason in (
            ("entrypoint.py", "RC6_LEGACY_ENTRYPOINT_DISABLED_USE_DEPLOY_V2"),
            ("j_main.py", "RC6_LEGACY_TRADING_ENTRYPOINT_DISABLED_USE_DEPLOY_V2"),
        ):
            for profile in ("IOL_REST", "PPI"):
                with self.subTest(filename=filename, profile=profile), tempfile.TemporaryDirectory() as tmp:
                    env = dict(os.environ, POROTA_RC6_MARKET_PROVIDER=profile,
                               POROTA_PPI_DIRECT_REST_RECOVERY="1", PAPER_V17_DB_PATH=str(Path(tmp) / "db"))
                    result = subprocess.run([sys.executable, str(ROOT / filename)],
                                            cwd=tmp, env=env, capture_output=True, text=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(reason, result.stderr)
                    self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_legacy_mode_launch_denied_before_lock_secret_env_or_custody(self):
        import porota_mode_manager as manager
        with tempfile.TemporaryDirectory() as tmp, patch.object(manager, "DATA", Path(tmp)), \
             patch.object(manager, "_begin_custody", side_effect=AssertionError("custody invoked")), \
             patch.object(manager, "env_file", side_effect=AssertionError("legacy env read")), \
             patch.object(manager, "_custody_session", side_effect=AssertionError("custody invoked")), \
             patch.object(manager, "observer_runtime_env", side_effect=AssertionError("env wrote")):
            for action in ("simulation", "simulacion"):
                with self.assertRaises(SystemExit) as blocked:
                    manager.main([action])
                self.assertEqual(blocked.exception.code, 79)
            with self.assertRaises(SystemExit) as blocked:
                manager.simulation(_session=object())
            self.assertEqual(blocked.exception.code, 79)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_mode_status_and_custody_stop_remain_available_without_launch(self):
        import porota_mode_manager as manager
        with tempfile.TemporaryDirectory() as tmp, patch.object(manager, "DATA", Path(tmp)), \
             patch.object(manager, "MODE_FILE", Path(tmp) / "operation_mode.json"), \
             patch.object(manager, "_begin_custody", return_value="fixture") as begin, \
             patch.object(manager, "status") as status, patch.object(manager, "stop") as stop, \
             patch.object(manager, "copy_output"):
            self.assertEqual(manager.main(["status"]), 0)
            status.assert_called_once()
            begin.assert_not_called()
            self.assertEqual(manager.main(["stop"]), 0)
            begin.assert_called_once()
            stop.assert_called_once_with(_session="fixture")


if __name__ == "__main__":
    unittest.main()
