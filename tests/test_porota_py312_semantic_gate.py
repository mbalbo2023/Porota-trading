"""The synthetic parity gate cannot certify or veto live market performance."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
import yaml

from scripts import porota_py312_runtime_benchmark as benchmark


ROOT=Path(__file__).resolve().parents[1]
REFERENCE=json.loads((ROOT / "tests/fixtures/rc6_py312_parity.json").read_text())


def qualified(monkeypatch):
    expected=REFERENCE["modern"]
    actual=deepcopy(expected)
    versions={"numpy":"2.5.5","scipy":"1.18.1","scikit-learn":"1.10.0","pandas":"2.3.3",
              "ppi-client":"1.3.0","websocket-client":"1.0.0","signalrcoreppi":"0.9.2","msgpack":"1.0.2"}
    monkeypatch.setattr(benchmark.importlib.metadata,"version",lambda name:versions[name])
    return actual,expected


def test_cross_runner_slowness_is_diagnostic_and_never_claims_live_pass(monkeypatch,capsys):
    actual,expected=qualified(monkeypatch)
    for key,value in REFERENCE["baseline_resources"].items():
        actual[key]=value*1.777
    monkeypatch.setattr(benchmark,"exercise",lambda:actual)
    benchmark.main()
    result=json.loads(capsys.readouterr().out)
    assert result["status"]==result["semantic_status"]=="PASS"
    assert result["numeric_max_abs_delta"]==0
    assert result["performance_scope"]=="OFFHOST_HISTORICAL_DIAGNOSTIC_ONLY"
    assert result["performance_diagnostic"]=="OUTSIDE_HISTORICAL_LIMITS"
    assert result["runtime_performance"]=="NO_VERIFICADO"
    assert set(result["historical_thresholds_exceeded"])==set(REFERENCE["baseline_resources"])
    assert result["historical_thresholds"]=={"cpu_median_20_iterations_seconds":1.25,
            "wall_median_20_iterations_seconds":1.5,"peak_rss_kib":1.15}


@pytest.mark.parametrize("mutate", [
    lambda x:x.update(python="3.11.16"),
    lambda x:x.update(msgpack_backend="msgpack._cmsgpack"),
    lambda x:x["vector"]["finance"].append(None),
    lambda x:x["vector"]["native"].append("wrong"),
    lambda x:x["vector"].__setitem__("broker_wire","wrong"),
    lambda x:x["vector"]["technical_flags"].append(None),
    lambda x:x["vector"]["numeric_values"].__setitem__(0,1e12),
    lambda x:x["vector"]["numeric_values"].pop(),
])
def test_semantic_mismatch_still_blocks(monkeypatch,mutate):
    actual,expected=qualified(monkeypatch)
    mutate(actual)
    with pytest.raises(AssertionError):
        benchmark.verify_semantics(actual,expected)


def test_missing_measurement_is_not_a_good_performance_result():
    receipt=benchmark.performance_diagnostic({},REFERENCE["baseline_resources"])
    assert receipt["performance_diagnostic"]==receipt["runtime_performance"]=="NO_VERIFICADO"
    assert receipt["ratios_to_offhost_311"] is None


def test_canonical_predeploy_enforces_process_and_semantic_receipt_not_runtime_claim():
    workflow=yaml.safe_load((ROOT/".github/workflows/porota-predeploy-v2.yml").read_text())
    steps=workflow["jobs"]["artifact-gate"]["steps"]
    run=next(s["run"] for s in steps if s["name"]=="Test code and actual PAPER HTTP behavior on the same image")
    assert 'docker start -a "$pyparity"' in run
    assert "{{.State.ExitCode}}|{{.State.OOMKilled}}" in run
    assert '.semantic_status == "PASS"' in run
    assert '.runtime_performance == "NO_VERIFICADO"' in run
    assert 'porota.python.semantic-parity.v2' in run
    assert 'scripts/porota_ci.py' in run and 'scripts/porota_ci_functional.py' in run
