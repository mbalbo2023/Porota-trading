"""The old performance archive capacity API is no longer a monitoring path."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_retired_performance_capacity_and_decoder_api_are_absent_from_monitor():
    source = (ROOT / "scripts/rc6_market_watch_readonly.py").read_text()
    tree = ast.parse(source)
    retired = {"performance_evidence_capacity_stat", "read_performance_report",
               "_performance_recorded_period", "_performance_segment_manifest", "_read_json_report",
               "PERFORMANCE_LIMIT_BY_SOURCE_SHA"}
    definitions = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    assert not retired & (definitions | names)
    # No hidden old archive reads have been embedded into the active monitor.
    assert ".performance.sqlite" not in source
    assert "rc6.performance-archive-report.v2" not in source
    assert "probe" in definitions and "recent_critical_host" in definitions
