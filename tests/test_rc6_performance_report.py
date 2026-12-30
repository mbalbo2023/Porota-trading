"""Retirement boundary: the old analytical archive reader and CLI are absent."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_retired_archive_report_and_cli_cannot_be_loaded():
    for path in ("rc6_performance/report.py", "scripts/rc6_performance_report.py"):
        assert not (ROOT / path).exists()
    assert importlib.util.find_spec("rc6_performance.report") is None
