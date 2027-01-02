"""Test collection order must not change which retention module is imported."""
import ast
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_no_test_prepends_unqualified_script_namespace():
    offenders = []
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        root = ast.parse(path.read_bytes())
        for node in ast.walk(root):
            if not isinstance(node, ast.Call):
                continue
            target = node.func
            if not isinstance(target, ast.Attribute) or target.attr not in {"insert", "append", "extend"}:
                continue
            if not (isinstance(target.value, ast.Attribute) and target.value.attr == "path"
                    and isinstance(target.value.value, ast.Name) and target.value.value.id == "sys"):
                continue
            if any(isinstance(item, ast.Constant) and item.value == "scripts"
                   for arg in node.args for item in ast.walk(arg)):
                offenders.append((path.name, node.lineno))
    assert offenders == []


@pytest.mark.parametrize("reverse", [False, True])
def test_retention_import_identity_after_other_test_collections(reverse):
    files = ["tests/test_rc6_a360_schedule_due_clock.py",
             "tests/test_rc6_iol_mcp_inventory.py",
             "tests/test_rc6_a242_retention_batches.py"]
    if reverse:
        files.reverse()
    script = """
import importlib
from pathlib import Path
import runpy
import sys
for name in sys.argv[1:]:
    runpy.run_path(name)
root = Path.cwd()
for name in ("rc6_source_retention_dryrun", "rc6_retention_batch_dryrun"):
    if not (Path(importlib.import_module(name).__file__).resolve() == root / (name + ".py")):
        raise AssertionError('RC6_CHILD_CHECK_FAILED: Path(importlib.import_module(name).__file__).resolve() == root / (name + ".py")')
    if not (Path(importlib.import_module("scripts." + name).__file__).resolve() == root / "scripts" / (name + ".py")):
        raise AssertionError('RC6_CHILD_CHECK_FAILED: Path(importlib.import_module("scripts." + name).__file__).resolve() == root / "scripts" / (name + ".py")')
if not (str(root / "scripts") not in sys.path):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: str(root / "scripts") not in sys.path')
"""
    subprocess.run([sys.executable, "-B", "-c", script, *files], cwd=ROOT,
                   check=True, timeout=60)


def test_control_watchdog_imports_exact_calendar_without_script_path():
    script = """
import importlib
from pathlib import Path
import sys
root = Path.cwd()
if not (str(root / "scripts") not in sys.path):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: str(root / "scripts") not in sys.path')
watchdog = importlib.import_module("scripts.rc6_schedule_watchdog")
calendar = importlib.import_module("scripts.rc6_market_watch_calendar")
if not (watchdog.observation_day is calendar.observation_day):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: watchdog.observation_day is calendar.observation_day')
if not (Path(calendar.__file__).resolve() == root / "scripts/rc6_market_watch_calendar.py"):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: Path(calendar.__file__).resolve() == root / "scripts/rc6_market_watch_calendar.py"')
if not ("rc6_market_watch_calendar" not in sys.modules):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: "rc6_market_watch_calendar" not in sys.modules')
if not ("rc6_a669_ppi_day_slot_guard" not in sys.modules):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: "rc6_a669_ppi_day_slot_guard" not in sys.modules')
if not (str(root / "scripts") not in sys.path):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: str(root / "scripts") not in sys.path')
"""
    subprocess.run([sys.executable, "-B", "-c", script], cwd=ROOT,
                   check=True, timeout=60)
