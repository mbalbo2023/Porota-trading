"""Retired Performance writer is physically absent; historical readers remain."""
import ast
import importlib.util
import json
import re
from pathlib import Path

from rc6_performance import report, segments


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "docs/audit/RC6_PERFORMANCE_RETIREMENT_SOURCE_CUSTODY_20261227.json"


def test_retired_performance_writer_cannot_be_imported_or_published():
    assert not (ROOT / "rc6_performance/capture.py").exists()
    assert importlib.util.find_spec("rc6_performance.capture") is None
    assert not hasattr(report, "worker_report_bytes")
    assert not hasattr(segments, "rollover_when_full")
    assert not hasattr(segments, "capture_write_guard")
    assert not hasattr(segments, "CREATE_TABLES")
    assert not hasattr(segments, "SHADOW_DISK_RESERVE_BYTES")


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


def test_legacy_monitor_cannot_present_archive_v2_as_current_publication(tmp_path):
    from scripts.rc6_market_watch_readonly import read_performance_report
    from tests.performance_archive_fixture import make_archive
    from rc6_performance.common import canonical

    archived = make_archive(tmp_path / "historical.db")
    output = tmp_path / "historical-analysis.json"
    output.write_text(canonical(report.evidence_report(archived)))
    value, metadata = read_performance_report(output)
    assert value is None and metadata["status"] == "HISTORICAL_ARCHIVE_ONLY"
    assert metadata["read_only"] is True
