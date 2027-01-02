"""Child interpreter assertions remain effective even when Python optimizes."""
import ast
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _child_program(path, function_name):
    source = (ROOT / path).read_text(encoding="utf-8")
    function = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == function_name
    )
    programs = [
        node.value for node in ast.walk(function)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and "\nimport " in node.value
    ]
    if len(programs) != 1:
        raise AssertionError("child program identity ambiguous")
    return programs[0]


@pytest.mark.parametrize(("path", "function_name", "expression", "poison"), [
    ("tests/test_rc6_capacity_promotion.py",
     "test_runtime_controller_does_not_load_historical_ppi_capacity",
     '"rc6_dynamic_universe.capacity" not in sys.modules',
     "sys.modules['rc6_dynamic_universe.capacity'] = None"),
    ("tests/test_rc6_live_entry_profiles.py",
     "test_neutral_capture_no_import_of_historical_evaluator",
     "'rc6_counterfactual_profiles' not in sys.modules",
     "sys.modules['rc6_counterfactual_profiles'] = None"),
    ("tests/test_rc6_test_module_identity.py",
     "test_retention_import_identity_after_other_test_collections",
     'str(root / "scripts") not in sys.path',
     "sys.path.insert(0, str(root / 'scripts'))"),
    ("tests/test_rc6_test_module_identity.py",
     "test_control_watchdog_imports_exact_calendar_without_script_path",
     '"rc6_market_watch_calendar" not in sys.modules',
     "sys.modules['rc6_market_watch_calendar'] = None"),
])
def test_child_safety_check_denies_wrong_identity_under_optimizer(path, function_name, expression, poison):
    program = _child_program(path, function_name)
    lines = program.splitlines()
    targets = [i for i, line in enumerate(lines)
               if line.strip() in (f"assert {expression}", f"if not ({expression}):")]
    assert len(targets) == 1
    index = targets[0]
    indent = lines[index][:len(lines[index]) - len(lines[index].lstrip())]
    lines.insert(index, indent + poison)
    result = subprocess.run(
        [sys.executable, "-O", "-B", "-c", "\n".join(lines)],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode != 0
    assert "AssertionError: RC6_CHILD_CHECK_FAILED" in result.stderr
