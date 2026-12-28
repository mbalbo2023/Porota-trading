"""Regression of the exact negative controls after their active-path migration."""
from importlib.util import find_spec
from pathlib import Path

import pytest

from scripts.rc6_retired_component_guard import denied, negative_scope_custody, scan

ROOT = Path(__file__).resolve().parents[1]
CONTROL_PATHS = (
    "tests/test_rc6_679_dashboard_factual_liveness.py",
    "tests/test_rc6_exit_admission_factual_veto.py",
    "tests/test_rc6_exit_historical_dashboard_marker.py",
    "tests/test_rc6_retired_macro_risk_boundary.py",
)


@pytest.mark.parametrize("rel", CONTROL_PATHS)
def test_migrated_exact_negative_spans_do_not_authorize_other_source(tmp_path, rel):
    source = (ROOT / rel).read_text(encoding="utf-8")
    reviewed, valid = negative_scope_custody(rel, source)
    assert valid and reviewed
    path = tmp_path / rel
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    assert scan(tmp_path, [rel]) == []
    lines = source.splitlines(keepends=True)
    retained = next(line for i, line in enumerate(lines, 1) if i in reviewed and denied(line))
    path.write_text(source + "\n# " + retained.strip() + "\n", encoding="utf-8")
    assert any(hit["reason"] == "RETIRED_REFERENCE" for hit in scan(tmp_path, [rel]))
    first = min(reviewed) - 1
    lines[first] = lines[first].rstrip("\n") + "  # modified binding\n"
    path.write_text("".join(lines), encoding="utf-8")
    assert scan(tmp_path, [rel])[0]["reason"] == "RETIRED_NEGATIVE_SCOPE_CHANGED"


def test_withdrawn_primary_provider_comparison_cannot_be_imported_or_packaged():
    module = "rc6_ppi_iol_reconciliation_rc6"
    assert not (ROOT / f"{module}.py").exists()
    assert not (ROOT / module).exists()
    assert find_spec(module) is None
