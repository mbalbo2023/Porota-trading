"""Both retired Performance writer and operational archive reader are absent."""
import ast
import hashlib
import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "docs/audit/RC6_PERFORMANCE_RETIREMENT_SOURCE_CUSTODY_20261227.json"


def test_retired_performance_writer_cannot_be_imported_or_published():
    for module in ("capture", "report", "segments"):
        assert not (ROOT / f"rc6_performance/{module}.py").exists()
        assert importlib.util.find_spec(f"rc6_performance.{module}") is None
    assert not (ROOT / "scripts/rc6_performance_report.py").exists()


def test_retired_test_source_receipts_are_exact_and_not_hidden_exclusions():
    registry = json.loads(REGISTRY.read_text())
    assert registry["schema"] == "RC6_PERFORMANCE_RETIREMENT_SOURCE_CUSTODY_V1"
    assert re.fullmatch("[a-f0-9]{40}",registry["source_commit"])
    seen = set()
    for entry in registry["removed_test_nodes"]:
        path = ROOT / entry["path"]
        assert re.fullmatch("[a-f0-9]{40}",entry["source_git_blob"])
        assert re.fullmatch("[a-f0-9]{64}",entry["source_sha256"])
        assert (ROOT / entry["successor_boundary"]).is_file()
        assert bool(path.exists()) == (entry["status"] == "MIXED_FILE_RETAINED")
        active = set()
        if path.exists():
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
                    active.add(node.name)
        for nodeid in entry["retired_base_nodeids"]:
            assert nodeid.startswith(entry["path"]+"::")
            assert nodeid not in seen and "*" not in nodeid
            assert nodeid.rsplit("::",1)[-1].split("[")[0] not in active
            seen.add(nodeid)
    assert len(seen) == registry["retired_nodeid_count"]
    assert registry["base_collection_count"] == len(seen)+registry["retained_nodeid_count"]
    retired_release = {row["nodeid"] for row in json.loads((ROOT / "ops/policy/retired-release-tests.json").read_text())}
    assert not seen & retired_release


def test_second_retirement_source_and_declared_selectors_are_accounted_for():
    from scripts.rc6_control_selector_identity import selectors
    registry = json.loads((ROOT / "docs/audit/RC6_PERFORMANCE_READER_RETIREMENT_SOURCE_CUSTODY_20261229.json").read_text())
    assert registry["schema"] == "RC6_PERFORMANCE_READER_RETIREMENT_SOURCE_CUSTODY_V1"
    assert registry["base_commit"] == "403a1dda0710ef0dda09158b44a934b1e632d255"
    assert registry["base_tree"] == "308656493f15b0f2d25ca0771f5f534ba9bf0fc4"
    assert registry["data_mutated"] is False
    assert registry["removed_sources"] == ["rc6_performance/report.py", "rc6_performance/segments.py",
        "scripts/rc6_performance_report.py", "tests/performance_archive_fixture.py"]
    assert all(not (ROOT / path).exists() for path in registry["removed_sources"])
    for row in registry["base_source_files"]:
        assert re.fullmatch(r"[a-f0-9]{40}", row["source_git_blob"])
        assert re.fullmatch(r"[a-f0-9]{64}", row["source_sha256"])
    moved = registry["moved_control_source"]
    assert moved["source"] == "rc6_performance/segments.py"
    assert moved["destination"] == "scripts/rc6_retired_performance_manifest.py"
    raw = (ROOT / moved["destination"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == moved["destination_sha256"]
    assert moved["purpose"] == "ONE_SHOT_DISPOSITION_MEMBERSHIP_ONLY"
    lines = raw.splitlines(keepends=True)
    current_functions = {
        node.name: hashlib.sha256(b"".join(lines[node.lineno - 1:node.end_lineno])).hexdigest()
        for node in ast.parse(raw).body if isinstance(node, ast.FunctionDef)
    }
    assert set(current_functions) == {"manifest_path", "evidence_paths"}
    assert current_functions == moved["base_function_span_sha256"]
    removed = set()
    for row in registry["test_selector_accounting"]:
        relative = row["path"]
        current = selectors(relative, (ROOT / relative).read_bytes())
        assert set(current) == set(row["retained_selectors"]) | set(row["new_selectors"])
        assert set(row["base_selectors"]) == set(row["retired_selectors"]) | set(row["retained_selectors"])
        assert not set(current) & set(row["retired_selectors"])
        assert not removed & set(row["retired_selectors"])
        assert all(current[name] == row["base_selectors"][name] for name in row["retained_selectors"]
                   if name not in row["modified_retained_selectors"])
        removed.update(row["retired_selectors"])
    assert len(removed) == registry["retired_declared_selector_count"]
    existing = {row["nodeid"] for row in json.loads((ROOT / "ops/policy/retired-release-tests.json").read_text())}
    assert not removed & existing
