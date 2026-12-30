"""Prevent source tests from importing the explicitly native-only FCI fixtures.

Static direct import boundary only; no claim about dynamic import resolution.
The native integration itself remains independently governed by test-policy.
"""
from pathlib import Path
import ast
import os

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
NATIVE_PATH = "tests/test_rc6_fund_native_paper.py"
NATIVE_MODULE = "test_rc6_fund_native_paper"
NATIVE_CLASSIFICATION = "ISOLATED_NAMESPACE_OWNER_INTEGRATION"


def _direct_native_imports(raw):
    # Ordinary static import spellings contain this ASCII identifier. Parsing
    # only candidates keeps this guard cheap across the full source tree.
    if NATIVE_MODULE.encode("ascii") not in raw:
        return []
    lines = []
    for node in ast.walk(ast.parse(raw)):
        if isinstance(node, ast.Import):
            matched = any(alias.name in {NATIVE_MODULE, "tests." + NATIVE_MODULE}
                          for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            matched = (node.module in {NATIVE_MODULE, "tests." + NATIVE_MODULE}
                       or ((node.module == "tests" or
                            (node.level > 0 and node.module is None))
                           and any(alias.name == NATIVE_MODULE for alias in node.names)))
        else:
            continue
        if matched:
            lines.append(node.lineno)
    return sorted(lines)


def _source_boundary_violations(root):
    scope = yaml.safe_load((root / "ops/policy/test-policy.yaml").read_bytes())["productive_scope"]
    assert scope["roots"] == ["."] and scope["python_files"] == "test_*.py"
    exclusions = scope["exclusions"]
    assert len(exclusions) == 1
    assert exclusions[0]["path"] == NATIVE_PATH
    assert exclusions[0]["classification"] == NATIVE_CLASSIFICATION
    violations = []
    for directory, subdirs, filenames in os.walk(root, followlinks=False):
        # Do not traverse git metadata, ignored environments or bytecode.
        subdirs[:] = [d for d in subdirs if not d.startswith(".") and
                      d not in {"__pycache__", "venv", "node_modules"}]
        for filename in filenames:
            if not (filename.startswith("test_") and filename.endswith(".py")):
                continue
            path = Path(directory) / filename
            relative = path.relative_to(root).as_posix()
            if relative == NATIVE_PATH or path.is_symlink():
                continue
            for line in _direct_native_imports(path.read_bytes()):
                violations.append((relative, line))
    return sorted(violations)


def test_generic_source_tests_do_not_import_native_only_fci_module():
    # Never turn a native ownership gate into a source-runner skip or bypass.
    assert _source_boundary_violations(ROOT) == []


@pytest.mark.parametrize("source", [
    "import tests.test_rc6_fund_native_paper",
    "import tests.test_rc6_fund_native_paper as native",
    "import test_rc6_fund_native_paper as native",
    "from tests.test_rc6_fund_native_paper import treasury_holding, native",
    "from tests import test_rc6_fund_native_paper as native",
    "from .test_rc6_fund_native_paper import native",
    "from . import test_rc6_fund_native_paper",
    "def deferred():\n    from tests.test_rc6_fund_native_paper import native as fixture",
])
def test_direct_native_import_boundary_detects_static_import_forms(source):
    assert _direct_native_imports(source.encode()) == [2 if source.startswith("def ") else 1]


def test_direct_native_import_boundary_does_not_classify_strings_or_other_modules():
    source = b'''# from tests.test_rc6_fund_native_paper import native
"from tests.test_rc6_fund_native_paper import native"
from tests.test_rc6_option_paper_execution import native
import tests.test_rc6_fund_native_paper_helper
'''
    assert _direct_native_imports(source) == []
