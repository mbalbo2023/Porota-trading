"""Retired provider Watch compatibility must never perform work."""
import importlib.util
import os
from pathlib import Path
import runpy
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parents[1] / "ae_ppi_api_watch.py"
DENIAL = "RC6_RETIRED_PROVIDER_WATCH_DISABLED"


class RetiredWatchBoundary(unittest.TestCase):
    def setUp(self):
        self.effects = []
        def blocked(label):
            def action(*args, **kwargs):
                self.effects.append(label)
                raise AssertionError("EXTERNAL_EFFECT:" + label)
            return action
        modules = {}
        for name, members in (
            ("requests", {"get": blocked("HTTP")}),
            ("dotenv", {"load_dotenv": Mock(side_effect=lambda: self.effects.append("DOTENV"))}),
            ("ac_db", {"connect": blocked("DB")}),
        ):
            module = ModuleType(name)
            for field, value in members.items():
                setattr(module, field, value)
            modules[name] = module
        for guard in (patch.dict(sys.modules, modules),
                      patch.dict(os.environ, {"PPI_API_WATCH_ENABLED": "true"})):
            guard.start()
            self.addCleanup(guard.stop)
        spec = importlib.util.spec_from_file_location("legacy_watch_fixture", SOURCE)
        self.watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.watch)

    def test_import_is_effect_free_and_env_cannot_reenable(self):
        self.assertEqual(self.effects, [])
        self.assertIs(self.watch.WATCH_ENABLED, False)

    def test_direct_probes_all_fail_closed(self):
        for name in ("check_pypi", "check_docs", "check_all", "cambios_recientes"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(RuntimeError, DENIAL):
                    getattr(self.watch, name)()
        self.assertEqual(self.effects, [])

    def test_response_schema_write_is_denied(self):
        notifier = Mock()
        with self.assertRaisesRegex(RuntimeError, DENIAL):
            self.watch.registrar_respuesta("market_data", {"fixture": 1}, notifier)
        notifier.assert_not_called()
        self.assertEqual(notifier.mock_calls, [])
        self.assertEqual(self.effects, [])

    def test_thread_cannot_start_even_with_env_opt_in(self):
        notifier = Mock()
        instance = self.watch.PPIAPIWatcher(notifier=notifier)
        with self.assertRaisesRegex(RuntimeError, DENIAL):
            instance.start()
        instance.stop()
        self.assertEqual(notifier.mock_calls, [])
        self.assertEqual(self.effects, [])

    def test_cli_fails_before_external_work(self):
        with self.assertRaisesRegex(SystemExit, DENIAL):
            runpy.run_path(str(SOURCE), run_name="__main__")
        self.assertEqual(self.effects, [])


if __name__ == "__main__":
    unittest.main()
