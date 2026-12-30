"""Startup timeout grouping preserves evidence and cannot authorize a fix/run."""
from copy import deepcopy
import json

import pytest

from scripts import rc6_rca_learning as rca
from tests.test_rc6_rca_typed_receipts import deployment, normalize, REGISTRY


def timeout():
    return deployment(phase="POSTFLIGHT", failure_signature="RUNTIME_STARTUP_TIMEOUT",
                      market_provider="IOL_REST", fixed_income_sale_requested=True,
                      transition_started=True, controller={"status": "PENDING",
                          "reason": "FI_PAPER_SALE_ACTIVATION_PENDING", "fixed_income_sale": {
                              "state": "SIGNER_PENDING", "model": "VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS",
                              "variants": None, "release_sha256": "1" * 64,
                              "policy_sha256": "2" * 64, "signer_pid": None,
                              "signer_key_sha256": None}})


def group(value):
    report = rca.analyze(normalize(value), REGISTRY)
    assert report["input_failures"] == 1
    assert report["go_decision"] == "NO_AUTOMATIC_GO"
    assert report["confirmed_rca_count"] == 0
    assert not report["auto_merge"] and not report["auto_deploy"] and not report["auto_trade"]
    row, = report["groups"]
    assert row["classification"] == "UNKNOWN"
    # Only the receipt digest is emitted; never the signer/controller values.
    serialized = json.dumps(report)
    assert "1" * 64 not in serialized and "2" * 64 not in serialized
    return row["dimensions"]


def test_timeout_exact_last_signer_wait_is_a_typed_symptom_not_proven_cause():
    dims = group(timeout())
    assert dims["component"] == "fixed_income_sale_signer_pending"
    assert dims["error_code"] == "RUNTIME_STARTUP_TIMEOUT"
    assert dims["failure_phase"] == "POSTFLIGHT"
    assert dims["process_state"] == "BLOQUEADO"


@pytest.mark.parametrize("key,value", [("market_provider", "PPI"),
    ("fixed_income_sale_requested", 1), ("transition_started", False),
    ("controller", None), ("controller", {"status": "PENDING", "reason": "FI_PAPER_SALE_ACTIVATION_PENDING"})])
def test_timeout_without_complete_signer_context_stays_generic(key, value):
    row = timeout()
    row[key] = value
    dims = group(row)
    assert dims["component"] == "runtime_startup"
    assert dims["error_code"] == "RUNTIME_STARTUP_TIMEOUT"


@pytest.mark.parametrize("key,value", [("state", "ACTIVE_PAPER"), ("signer_pid", 10),
    ("signer_key_sha256", "a" * 64), ("model", None), ("variants", True),
    ("release_sha256", "PRIVATE_TOKEN"), ("policy_sha256", "z" * 64), ("extra", "PRIVATE_TOKEN")])
def test_timeout_unverified_or_incoherent_signer_evidence_stays_generic(key, value):
    row = timeout()
    row["controller"]["fixed_income_sale"][key] = value
    dims = group(row)
    assert dims["component"] == "runtime_startup"
    assert dims["error_code"] == "RUNTIME_STARTUP_TIMEOUT"


@pytest.mark.parametrize("field,value", [("phase", "COMPLETE"),
    ("transport_failure", "OTHER"), ("state", "NO_VERIFICADO")])
def test_timeout_wrong_host_failure_context_has_no_typed_mapping(field, value):
    row = timeout()
    row[field] = value
    assert group(row)["error_code"] == "UNKNOWN"


def test_generic_and_observed_last_signer_wait_have_distinct_fingerprints_without_double_count():
    observed = timeout()
    generic = deepcopy(observed)
    del generic["controller"]
    report = rca.analyze({"schema_version": 1,
        "events": normalize(observed)["events"] + normalize(generic)["events"]}, REGISTRY)
    assert report["input_failures"] == report["distinct_signatures"] == 2
