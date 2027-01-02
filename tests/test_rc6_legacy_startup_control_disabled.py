"""Legacy startup HTTP route may not recreate a parallel PAPER authority."""
import ast
from pathlib import Path
import importlib.util
import sys
import tempfile
from typing import Optional
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]

def load_handler(auth):
    source = ast.parse((ROOT / "o_dashboard.py").read_text(encoding="utf-8"))
    body = next(n for n in source.body if isinstance(n, ast.FunctionDef) and n.name == "testing_autorizar")
    body.decorator_list = []
    module = {"Query": lambda default: default, "Header": lambda default: default,
              "Optional": Optional, "_check_auth": auth}
    exec(compile(ast.Module(body=[body], type_ignores=[]), str(ROOT / "o_dashboard.py"), "exec"), module)
    return module["testing_autorizar"]

class LegacyStartupControlDisabled(unittest.TestCase):
    def test_paper_legacy_modes_do_not_mutate_startup_or_trace(self):
        auth = Mock()
        handler = load_handler(auth)
        for mode in ("SIMULACION", "DETENIDO", "REAL", "invalid"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                spec = importlib.util.spec_from_file_location("ao_startup_gate", ROOT/"ao_startup_gate.py")
                gate = importlib.util.module_from_spec(spec)
                with patch.dict(sys.modules, {"ao_startup_gate": gate}):
                    spec.loader.exec_module(gate)
                    gate.STARTUP_STATE_PATH = str(Path(tmp)/"startup.json")
                    gate.TESTING_LOG_PATH = str(Path(tmp)/"trace.jsonl")
                    before = gate.estado_actual()
                    result = handler("test", mode, "Bearer test")
                    self.assertEqual(list(Path(tmp).iterdir()), [])
                    self.assertEqual(gate.estado_actual(), before)
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["motivo"], "LEGACY_STARTUP_CONTROL_DISABLED_USE_DEPLOY_V2")
        self.assertEqual(auth.call_count, 4)

    def test_authentication_is_preserved_before_any_legacy_control(self):
        auth = Mock(side_effect=PermissionError("denied"))
        handler=load_handler(auth)
        gate=Mock()
        with patch.dict(sys.modules, {"ao_startup_gate":gate}):
            with self.assertRaises(PermissionError):
                handler("bad","SIMULACION",None)
        auth.assert_called_once_with("bad",None)
        gate.autorizar.assert_not_called()

if __name__ == "__main__":
    unittest.main()
