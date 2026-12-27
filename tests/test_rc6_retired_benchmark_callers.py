"""Retired PPI benchmark may remain synthetic QA, never a new active caller."""
import ast
import re
from pathlib import Path

import pytest

from tests.test_rc6_retired_incident_host_entrypoints import (
    _incident_caller_source,
    _incident_caller_source_paths,
)

ROOT = Path(__file__).resolve().parents[1]
OWNER = Path("rc6_dynamic_universe/benchmark.py")


PACKAGE = "rc6_dynamic_universe"
MODULE = PACKAGE + ".benchmark"
QUALIFIED = re.compile(r"(?<![A-Za-z0-9_])rc6_dynamic_universe[./\\]benchmark(?![A-Za-z0-9_])")
PACKAGE_IMPORT = re.compile(
    r"\bfrom\s+rc6_dynamic_universe\s+import\s*\(?\s*"
    r"(?:[A-Za-z_][A-Za-z0-9_]*(?:\s+as\s+[A-Za-z_][A-Za-z0-9_]*)?\s*,\s*)*"
    r"benchmark\b"
)


def _relative_module(name, package):
    if not name.startswith("."):
        return name
    tail = name.lstrip(".")
    level = len(name) - len(tail)
    parts = package.split(".") if package else []
    if level > len(parts):
        return ""
    return ".".join(parts[:len(parts) - level + 1] + ([tail] if tail else []))


def _literal(node):
    return node.value if isinstance(node, ast.Constant) and type(node.value) is str else None


def _python_references(relative, source):
    # Parse only Python bearing an exact package/member coordinate, or Python
    # inside the package (relative imports need not mention its full name).
    if PACKAGE not in relative.parts and PACKAGE not in source and "benchmark" not in source:
        return set()
    try:
        tree = ast.parse(source, filename=relative.as_posix())
    except SyntaxError as error:
        raise AssertionError(("RETIRED_BENCHMARK_SOURCE_UNPARSEABLE", relative.as_posix())) from error
    parts = relative.parent.parts
    package = ".".join(parts[parts.index(PACKAGE):]) if PACKAGE in parts else ".".join(parts)
    nodes = tuple(ast.walk(tree))
    aliases, loaders, importlibs = {PACKAGE}, {"__import__"}, {"importlib"}
    builtins_modules = {"builtins"}
    reasons = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for entry in node.names:
                if entry.name == PACKAGE:
                    aliases.add(entry.asname or PACKAGE)
                if entry.name == "importlib":
                    importlibs.add(entry.asname or "importlib")
                if entry.name == "builtins":
                    builtins_modules.add(entry.asname or "builtins")
                if entry.name == MODULE or entry.name.startswith(MODULE + "."):
                    reasons.add("MODULE_IMPORT")
        elif isinstance(node, ast.ImportFrom):
            module = _relative_module("." * node.level + (node.module or ""), package)
            if module == MODULE or module.startswith(MODULE + "."):
                reasons.add("MODULE_IMPORT")
            if module == PACKAGE and any(a.name == "benchmark" for a in node.names):
                reasons.add("PACKAGE_MEMBER_IMPORT")
            if module == "importlib":
                loaders.update(a.asname or a.name for a in node.names if a.name == "import_module")
            if module == "builtins":
                loaders.update(a.asname or a.name for a in node.names if a.name == "__import__")

    def loader(node):
        if not isinstance(node, ast.Call):
            return False
        f = node.func
        return ((isinstance(f, ast.Name) and f.id in loaders)
                or (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                    and ((f.attr == "import_module" and f.value.id in importlibs)
                         or (f.attr == "__import__" and f.value.id in builtins_modules))))

    def loader_name(node):
        if node.args:
            return _literal(node.args[0])
        return next((_literal(kw.value) for kw in node.keywords if kw.arg == "name"), None)

    def package_expr(node):
        return ((isinstance(node, ast.Name) and node.id in aliases)
                or (loader(node) and loader_name(node) == PACKAGE))

    for node in nodes:
        if isinstance(node, ast.Constant) and type(node.value) is str:
            if QUALIFIED.search(node.value) or PACKAGE_IMPORT.search(node.value):
                reasons.add("LITERAL_MODULE_REFERENCE")
        if isinstance(node, ast.Attribute) and node.attr == "benchmark" and package_expr(node.value):
            reasons.add("PACKAGE_MEMBER_ACCESS")
        if not isinstance(node, ast.Call):
            continue
        if (isinstance(node.func, ast.Name) and node.func.id == "getattr"
                and len(node.args) >= 2 and package_expr(node.args[0]) and _literal(node.args[1]) == "benchmark"):
            reasons.add("PACKAGE_MEMBER_ACCESS")
        if not loader(node):
            continue
        name = loader_name(node)
        if name is None:
            continue
        keywords = {kw.arg: kw.value for kw in node.keywords}
        anchor = keywords.get("package", node.args[1] if len(node.args) > 1 else None)
        anchor_package = _literal(anchor)
        if isinstance(anchor, ast.Name) and anchor.id == "__package__":
            anchor_package = package
        module = _relative_module(name, anchor_package or "")
        if module == MODULE or module.startswith(MODULE + "."):
            reasons.add("LITERAL_DYNAMIC_IMPORT")
        fromlist = keywords.get("fromlist", node.args[3] if len(node.args) > 3 else None)
        level = keywords.get("level", node.args[4] if len(node.args) > 4 else None)
        if isinstance(level, ast.Constant) and type(level.value) is int and 0 < level.value <= len(parts):
            module = _relative_module("." * level.value + name, package)
        if module == MODULE or (module == PACKAGE and isinstance(fromlist, (ast.List, ast.Tuple))
                               and any(_literal(item) == "benchmark" for item in fromlist.elts)):
            reasons.add("LITERAL_DYNAMIC_IMPORT")
    return reasons


def _benchmark_references(relative, source):
    reasons = set()
    # Only the actual historical owner may have its own module path. A copy
    # below any alternate source root or as a package initializer is forbidden.
    if relative != OWNER and QUALIFIED.search(relative.as_posix()):
        reasons.add("DUPLICATE_MODULE_PATH")
    if QUALIFIED.search(source) or PACKAGE_IMPORT.search(source):
        reasons.add("EXACT_MODULE_REFERENCE")
    if relative.suffix.lower() in {".py", ".pyi"}:
        reasons.update(_python_references(relative, source))
    return reasons


def _assert_no_benchmark_callers(root, paths):
    hits, scanned = [], 0
    for relative in sorted(set(paths)):
        if not _incident_caller_source(relative):
            continue
        path = root / relative
        assert not path.is_symlink() and path.is_file(), (
            "RETIRED_BENCHMARK_SOURCE_INVALID", relative.as_posix()
        )
        scanned += 1
        hits.extend((relative.as_posix(), reason) for reason in
                    sorted(_benchmark_references(relative, path.read_text(encoding="utf-8"))))
    assert scanned, "RETIRED_BENCHMARK_SOURCE_EMPTY"
    assert not hits, ("RETIRED_BENCHMARK_CALLER", hits)


def _write(root, path, body):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")


MUTANTS = [
    ("worker.py", "from rc6_dynamic_universe.benchmark import run_benchmark as measure\n"),
    ("worker.py", "import rc6_dynamic_universe.benchmark as old\n"),
    ("worker.py", "from rc6_dynamic_universe import benchmark as old\n"),
    ("rc6_dynamic_universe/worker.py", "from . import benchmark as old\n"),
    ("rc6_dynamic_universe/worker.py", "from .benchmark import run_benchmark\n"),
    ("rc6_dynamic_universe/sub/worker.py", "from ..benchmark import run_benchmark\n"),
    ("worker.py", 'from importlib import import_module as load\nload("rc6_dynamic_universe.benchmark")\n'),
    ("worker.py", 'from importlib import import_module as load\nload(".benchmark", package="rc6_dynamic_universe")\n'),
    ("rc6_dynamic_universe/worker.py", 'importlib.import_module(".benchmark", __package__)\n'),
    ("worker.py", 'import rc6_dynamic_universe as u\nu.benchmark.run_benchmark()\n'),
    ("worker.py", 'import rc6_dynamic_universe as u\ngetattr(u, "benchmark")\n'),
    ("worker.py", '__import__("rc6_dynamic_universe", fromlist=["benchmark"])\n'),
    (".github/workflows/rogue.yml", "run: python -m rc6_dynamic_universe.benchmark\n"),
    ("systemd/rogue.service", "ExecStart=python rc6_dynamic_universe/benchmark.py\n"),
    ("ops/policy/rogue.json", '{"module":"rc6_dynamic_universe.benchmark","call":"run_benchmark"}\n'),
    ("scripts/rogue.sh", 'python -c "from rc6_dynamic_universe import benchmark"\n'),
    ("alternate/rc6_dynamic_universe/benchmark.py", "# copied retired module\n"),
    ("rc6_dynamic_universe/benchmark/__init__.py", "# duplicate package identity\n"),
    ("docs/executable.py", "from rc6_dynamic_universe.benchmark import run_benchmark\n"),
]


@pytest.mark.parametrize("path,body", MUTANTS)
def test_retired_benchmark_mutants_fail_closed(tmp_path, path, body):
    _write(tmp_path, path, body)
    assert not (tmp_path / ".git").exists()
    with pytest.raises(AssertionError, match="RETIRED_BENCHMARK_CALLER"):
        _assert_no_benchmark_callers(tmp_path, _incident_caller_source_paths(tmp_path))


@pytest.mark.parametrize("body", [
    'from importlib import import_module as load\nload(name=".benchmark", package="rc6_dynamic_universe")\n',
    'from importlib import import_module as load\nload("rc6_dynamic_universe." "benchmark")\n',
    'from rc6_dynamic_universe import live, benchmark as old\n',
    'import importlib as il\nil.import_module("rc6_dynamic_universe\\x2ebenchmark")\n',
])
def test_literal_import_alias_and_keyword_mutants_fail_closed(tmp_path, body):
    _write(tmp_path, "worker.py", body)
    with pytest.raises(AssertionError, match="RETIRED_BENCHMARK_CALLER"):
        _assert_no_benchmark_callers(tmp_path, _incident_caller_source_paths(tmp_path))


@pytest.mark.parametrize("body", [
    'import builtins as b\nb.__import__("rc6_dynamic_universe", fromlist=["benchmark"]).benchmark.run_benchmark(...)\n',
    'from builtins import __import__ as load\nload("rc6_dynamic_universe", fromlist=["benchmark"])\n',
])
def test_literal_builtin_loader_alias_mutants_fail_closed(tmp_path, body):
    _write(tmp_path, "worker.py", body)
    with pytest.raises(AssertionError, match="RETIRED_BENCHMARK_CALLER"):
        _assert_no_benchmark_callers(tmp_path, _incident_caller_source_paths(tmp_path))


def test_benchmark_historical_fixture_and_offline_review_remain_allowed(tmp_path):
    _write(tmp_path, OWNER, "def run_benchmark():\n    return None\n")
    _write(tmp_path, "tests/test_archived.py", "from rc6_dynamic_universe.benchmark import run_benchmark\n")
    _write(tmp_path, "docs/audit/archive.md", "Historical rc6_dynamic_universe.benchmark\n")
    _write(tmp_path, "scripts/offline.py",
           "from rc6_dynamic_universe.promotion import resolve_capacity_policy\n")
    _write(tmp_path, "ops/policy/control.json", '{"selector":"tests/test_rc6_ppi_capacity_benchmark.py::test_old"}')
    _write(tmp_path, "unrelated.py", "from statistics_lab import benchmark\n")
    _assert_no_benchmark_callers(tmp_path, _incident_caller_source_paths(tmp_path))


def test_retired_benchmark_callers_absent_from_current_source():
    paths = _incident_caller_source_paths(ROOT)
    assert {OWNER, Path("rc6_paper_selector_core.py"), Path("scripts/rc6_ppi_capacity_benchmark.py"),
            Path(".github/workflows/porota-predeploy-v2.yml")} <= set(paths)
    _assert_no_benchmark_callers(ROOT, paths)
