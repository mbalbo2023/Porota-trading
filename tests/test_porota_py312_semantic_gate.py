"""The synthetic parity gate cannot certify or veto live market performance."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest
import yaml

from scripts import porota_py312_runtime_benchmark as benchmark


ROOT=Path(__file__).resolve().parents[1]
REFERENCE=json.loads((ROOT / "tests/fixtures/rc6_py312_parity.json").read_text())


def qualified(monkeypatch, *, archive_sdk=False):
    """Historical non-native values and the separately pinned current native domain."""
    expected=REFERENCE["modern"]
    actual=deepcopy(expected)
    actual["vector"]["native"]=list(benchmark.CANONICAL_NATIVE_DIGESTS)
    actual["native_digest_domain"]=benchmark.CANONICAL_NATIVE_DOMAIN
    actual["native_sha256"]=benchmark.CANONICAL_NATIVE_SHA256
    versions={"numpy":"2.5.5","scipy":"1.18.1","scikit-learn":"1.10.0","pandas":"2.3.3",
              "websocket-client":"1.0.0","msgpack":"1.0.2"}
    if archive_sdk:
        versions.update({"ppi-client":"1.3.0","signalrcoreppi":"0.9.2","requests-toolbelt":"1.0.0"})
    looked_up=[]
    def version(name):
        looked_up.append(name)
        return versions[name]  # Active parity fails if it attempts a retired SDK lookup.
    monkeypatch.setattr(benchmark.importlib.metadata,"version",version)
    return actual,expected,looked_up,versions


def test_current_native_inputs_match_canonical_json_contract(monkeypatch):
    actual,expected,_,_=qualified(monkeypatch)
    # Independent stdlib authority, not a clone of the historic native digest.
    digests = [hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                allow_nan=False, default=str).encode("ascii")).hexdigest()
               for value in benchmark.canonical_native_inputs()]
    aggregate = hashlib.sha256(json.dumps(digests, separators=(",", ":")).encode("ascii")).hexdigest()
    assert tuple(digests)==benchmark.CANONICAL_NATIVE_DIGESTS
    assert aggregate==benchmark.CANONICAL_NATIVE_SHA256
    assert digests!=expected["vector"]["native"]
    assert aggregate!=expected["native_sha256"]
    assert hashlib.sha256(json.dumps(expected["vector"]["native"], separators=(",", ":")).encode("ascii")).hexdigest()==expected["native_sha256"]
    actual["vector"]["native"] = digests
    actual["native_sha256"] = aggregate
    assert benchmark.verify_semantics(actual,expected)==0


@pytest.mark.parametrize("archive_sdk", [False, True], ids=["active-sdk-absent", "archival-overlay"])
def test_cross_runner_slowness_is_diagnostic_and_never_claims_live_pass(monkeypatch,capsys,archive_sdk):
    actual,expected,looked_up,_=qualified(monkeypatch,archive_sdk=archive_sdk)
    for key,value in REFERENCE["baseline_resources"].items():
        actual[key]=value*1.777
    calls=[]
    def exercise(*,archive_sdk):
        calls.append(archive_sdk)
        return actual
    monkeypatch.setattr(benchmark,"exercise",exercise)
    scope_checks=[]
    monkeypatch.setattr(benchmark,"_sdk_scope_check",scope_checks.append)
    # Exercise argument flow and the guard installation without loading either
    # archived SDK in this test. Actual package presence, wire/ABI and overlay
    # scope remain mandatory in the two real benchmark subprocesses in CI.
    monkeypatch.setattr(benchmark.sys,"argv",["benchmark"]+(["--archive-sdk"] if archive_sdk else []))
    monkeypatch.setattr(benchmark.sys,"meta_path",list(benchmark.sys.meta_path))
    original_finders=sum(isinstance(f,benchmark.SDKDenyFinder) for f in benchmark.sys.meta_path)
    native={"scope":"OFFHOST_SYNTHETIC_NATIVE_IOL","cases":3,
            "result_sha256":"a"*64,"identity_mismatch_rejected":True,"currency_mismatch_depth_rejected":True}
    native_calls=[]
    def native_vector():
        native_calls.append(True)
        return native
    monkeypatch.setattr(benchmark,"iol_native_vector",native_vector)
    benchmark.main()
    result=json.loads(capsys.readouterr().out)
    assert calls==[archive_sdk]
    assert scope_checks==(["ARCHIVE_FIXTURES"]*2 if archive_sdk else ["ACTIVE"]*2)
    assert sum(isinstance(f,benchmark.SDKDenyFinder) for f in benchmark.sys.meta_path)==original_finders+(0 if archive_sdk else 1)
    assert result["schema"]==("porota.python.archive-sdk-parity.v1" if archive_sdk else "porota.python.semantic-parity.v2")
    assert result["sdk_scope"]==("PINNED_OFFHOST_OVERLAY_ONLY" if archive_sdk else "SDK_ABSENT")
    assert native_calls==([] if archive_sdk else [True])
    if archive_sdk:
        assert "iol_native_vector" not in result
        assert {"ppi-client","signalrcoreppi"} <= set(looked_up)
    else:
        assert result["iol_native_vector"]==native
        assert not {"ppi-client","signalrcoreppi"} & set(looked_up)
    assert result["status"]==result["semantic_status"]=="PASS"
    assert result["numeric_max_abs_delta"]==0
    assert result["native_digest_domain"]==benchmark.CANONICAL_NATIVE_DOMAIN
    assert result["native_sha256"]==benchmark.CANONICAL_NATIVE_SHA256
    assert result["performance_scope"]=="OFFHOST_HISTORICAL_DIAGNOSTIC_ONLY"
    assert result["performance_diagnostic"]=="OUTSIDE_HISTORICAL_LIMITS"
    assert result["runtime_performance"]=="NO_VERIFICADO"
    assert set(result["historical_thresholds_exceeded"])==set(REFERENCE["baseline_resources"])
    assert result["historical_thresholds"]=={"cpu_median_20_iterations_seconds":1.25,
            "wall_median_20_iterations_seconds":1.5,"peak_rss_kib":1.15}


@pytest.mark.parametrize("archive_sdk", [False, True], ids=["active-sdk-absent", "archival-overlay"])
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
def test_semantic_mismatch_still_blocks(monkeypatch,mutate,archive_sdk):
    actual,expected,_,_=qualified(monkeypatch,archive_sdk=archive_sdk)
    mutate(actual)
    with pytest.raises(AssertionError):
        benchmark.verify_semantics(actual,expected,archive_sdk=archive_sdk)


@pytest.mark.parametrize("archive_sdk", [False, True], ids=["active-sdk-absent", "archival-overlay"])
@pytest.mark.parametrize("mutate,reason", [
    (lambda x:x.pop("native_digest_domain"), "native_domain"),
    (lambda x:x.update(native_digest_domain="HISTORICAL_BINARY_SNAPSHOT"), "native_domain"),
    (lambda x:x["vector"].pop("native"), "native"),
    (lambda x:x["vector"]["native"].pop(), "native"),
    (lambda x:x["vector"]["native"].reverse(), "native"),
    (lambda x:x["vector"]["native"].__setitem__(0,"0"*64), "native"),
    (lambda x:x["vector"]["native"].__setitem__(0,True), "native"),
    (lambda x:x.pop("native_sha256"), "native_sha256"),
    (lambda x:x.update(native_sha256="0"*64), "native_sha256"),
    (lambda x:x.update(native_sha256=None), "native_sha256"),
])
def test_current_native_exact_domain_and_hash_mutations_block(monkeypatch,mutate,reason,archive_sdk):
    actual,expected,_,_=qualified(monkeypatch,archive_sdk=archive_sdk)
    mutate(actual)
    with pytest.raises(AssertionError, match="PARITY_MISMATCH:"+reason+"$"):
        benchmark.verify_semantics(actual,expected,archive_sdk=archive_sdk)


@pytest.mark.parametrize("archive_sdk", [False, True], ids=["active-sdk-absent", "archival-overlay"])
def test_historical_snapshot_vector_is_not_current_canonical_json(monkeypatch,archive_sdk):
    actual,expected,_,_=qualified(monkeypatch,archive_sdk=archive_sdk)
    actual["vector"]["native"]=deepcopy(expected["vector"]["native"])
    actual["native_sha256"]=expected["native_sha256"]
    with pytest.raises(AssertionError, match="PARITY_MISMATCH:native$"):
        benchmark.verify_semantics(actual,expected,archive_sdk=archive_sdk)


@pytest.mark.parametrize("archive_sdk", [False, True], ids=["active-sdk-absent", "archival-overlay"])
def test_common_version_mismatch_still_blocks(monkeypatch,archive_sdk):
    actual,expected,_,versions=qualified(monkeypatch,archive_sdk=archive_sdk)
    versions["msgpack"]="1.0.3"
    with pytest.raises(AssertionError):
        benchmark.verify_semantics(actual,expected,archive_sdk=archive_sdk)


@pytest.mark.parametrize("dist",["ppi-client","signalrcoreppi"])
def test_archival_sdk_pin_mismatch_still_blocks(monkeypatch,dist):
    actual,expected,_,versions=qualified(monkeypatch,archive_sdk=True)
    versions[dist]="0.0.0"
    with pytest.raises(AssertionError):
        benchmark.verify_semantics(actual,expected,archive_sdk=True)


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
    assert '.sdk_scope == "SDK_ABSENT"' in run and '.iol_native_vector.cases == 3' in run
    assert 'docker start -a "$archiveparity"' in run
    assert 'porota.python.archive-sdk-parity.v1' in run
    assert '.sdk_scope == "PINNED_OFFHOST_OVERLAY_ONLY"' in run
    assert 'dst=/run/rc6-archive-sdk,readonly' in run
    assert '-m scripts.porota_py312_runtime_benchmark --archive-sdk' in run
    assert 'scripts/porota_ci.py' in run and 'scripts/porota_ci_functional.py' in run
