"""The real #256 browser aggregate outgrew the host-command receipt.

Observed size: 173567 bytes; artifact 16226681176 from run 48178176454.
Archive SHA256: 1d655114de69f213c3ebf7ba76f2d28ca5174caa8b7ee853368dc1afdf385008.
Recreate its aggregate structure with synthetic values, not production data.
"""
from copy import deepcopy
import io
import json

import pytest

from scripts import porota_actions_host as host
from scripts import rc6_dashboard_playwright_postdeploy as browser
from tests import test_porota_actions_host as host_fixtures


def test_projection_timing_never_credits_or_copies_an_unverified_header():
    proof = {"response_ms": 870}
    for header in (None, "unknown", "projection;dur=8712.00", "projection;dur=30.99, store;dur=INVALID"):
        browser.capture_menu_timing(proof, header)
        assert proof == {"response_ms": 870}
    browser.capture_menu_timing(proof, "projection;dur=730.11, store;dur=306.12")
    assert proof == dict(response_ms=870, server_projection_ms=730.11,
                         store_query_ms=306.12, outside_projection_ms=139.89)


def evidence():
    case = host_fixtures.HostTransportTests()
    case.setUp()
    runtime, dashboard = case.promotion_evidence()
    counts = ("available", *host.DASHBOARD_DETAIL_CHECKS)
    dashboard.update(browser="chromium", javascript_error_count=0)
    for index, row in enumerate(dashboard["routes"]):
        row.update(menu_click_verified=True, first_page_details=host_fixtures.detail_counts(10 if index < 6 else 5),
                   tablet_first_page_details=host_fixtures.detail_counts(10 if index < 6 else 5))
    for viewport in ("first_page_details", "tablet_first_page_details"):
        dashboard[viewport] = {key: sum(row[viewport][key] for row in dashboard["routes"]) for key in counts}
    families = {}
    for family in ("BONOS", "CAUCIONES", "FCI", "LETRAS", "OBLIGACIONES"):
        families[family] = []
        for offset in range(0, 100, 10):
            families[family].append({**{key: dashboard[key] for key in host.RELEASE_COORDINATES},
                "offset": offset, "as_of": "2026-12-08T22:48:28.720346+00:00", "market_phase": "CLOSED",
                "rows": [{"instrument": f"FIXTURE.{family}.{offset + index}", "state": "CLOSED",
                    "currency": "ARS", "reason": "FIXTURE_HORIZON_EXIT", "basis": "HISTORICAL_REPLAY",
                    "entry_at": "2026-12-04T18:02:35+00:00", "entry_book_at": "2026-12-04T18:02:35+00:00",
                    "exit_at": "2026-12-04T18:32:36+00:00", "exit_book_at": "2026-12-04T18:32:36+00:00",
                    "source_at": "2026-12-05T16:12:04.218464+00:00", "source_age_seconds": 283016.7,
                    "entry_cash": "100.10", "entry_fee": "0.10", "exit_cash": "101.90", "exit_fee": "0.10",
                    "quantity_vn": "10", "net_pnl": "1.80", "reference_sha256": "f" * 64}
                    for index in range(10)]})
    dashboard["family_execution"] = {"state": "VALIDADO_RUNTIME", "families": families}
    semantics = {f"M{index}": {group: {f"criterion-{number}": {"status": "NO_VERIFICADO",
        "observed_at": "", "source": "", "source_sha": "", "deployment_sha": ""}
        for number in range(6)} for group in ("campaign-criterion", "daily-criterion")}
        for index in range(12)}
    dashboard["milestone_semantics"] = semantics
    dashboard["learning_receipts"] = {"milestone_semantics": deepcopy(semantics), "decision_comparison_visible": True}
    return runtime, dashboard


def run_audit(monkeypatch, path, dashboard_path):
    monkeypatch.setattr("sys.argv", ["actions_host", "audit-promotion", "--receipt", str(path),
        "--dashboard-receipt", str(dashboard_path), "--promotion-operation", "deploy",
        "--host-outcome", "success", "--dashboard-outcome", "success"])
    with pytest.raises(SystemExit) as stopped:
        host.main()
    return stopped.value.code, json.loads(path.read_bytes())


def test_large_canonical_aggregate_survives_writer_reader_and_cli_audit(tmp_path, monkeypatch):
    runtime, dashboard = evidence()
    raw = json.dumps(dashboard, sort_keys=True).encode()
    assert 173567 < len(raw) < host.DASHBOARD_RECEIPT_MAX_BYTES
    with pytest.raises(ValueError, match="^HOST_RECEIPT_OVERSIZE$"):
        host.decode_receipt(raw)  # The host-command boundary stays exactly as strict.
    runtime_path, dashboard_path = tmp_path / "runtime.json", tmp_path / "dashboard.json"
    runtime_path.write_text(json.dumps(runtime))
    physical = deepcopy(runtime["deployment_phases"]["physical_installation"])
    assert browser.write_receipt(dashboard_path, dashboard) == dashboard
    assert not dashboard_path.with_suffix(".json.tmp").exists()
    assert host.read_local_receipt(dashboard_path) == {}  # Reproduces the previous wrong-reader result.
    assert host.read_local_dashboard_receipt(dashboard_path) == dashboard
    code, audited = run_audit(monkeypatch, runtime_path, dashboard_path)
    # CLI must persist physical and bounded postflight evidence, but must fail
    # final certification when universal SQL remains unverified.
    assert code == 1
    assert audited["deployment_phases"]["integral_audit"]["state"] == "NO_VERIFICADO"
    assert audited["deployment_phases"]["integral_audit"]["bounded_postflight_state"] == "VALIDADO_RUNTIME"
    assert all(audited["deployment_phases"]["integral_audit"]["checks"].values())
    assert audited["deployment_phases"]["physical_installation"] == physical
    assert audited["source_sha"] == runtime["source_sha"]
    assert audited["real_orders_sent"] == 0


@pytest.mark.parametrize("key,value", [("source_sha", "f" * 40), ("source_tree", "f" * 40),
    ("image_id", "sha256:" + "f" * 64), ("attempt", "100-1"), ("dashboard_cid", "f" * 64)])
def test_valid_json_never_substitutes_another_installed_identity(tmp_path, monkeypatch, key, value):
    runtime, dashboard = evidence()
    dashboard[key] = value
    path, dashboard_path = tmp_path / "runtime.json", tmp_path / "dashboard.json"
    path.write_text(json.dumps(runtime))
    browser.write_receipt(dashboard_path, dashboard)
    code, audited = run_audit(monkeypatch, path, dashboard_path)
    assert code == 1 and audited["state"] == "VALIDADO_RUNTIME"
    assert audited["deployment_phases"]["physical_installation"] == runtime["deployment_phases"]["physical_installation"]
    assert audited["deployment_phases"]["integral_audit"]["checks"]["dashboard_playwright"] is False


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_nonfinite_values_are_rejected_at_any_depth(token):
    raw = ('{"schema":"' + host.DASHBOARD_RECEIPT_SCHEMA + '","state":"NO_VERIFICADO",'
           '"nested":[{"value":' + token + '}]}').encode()
    with pytest.raises(ValueError, match="^DASHBOARD_RECEIPT_NONFINITE$"):
        host.decode_dashboard_receipt(raw)


@pytest.mark.parametrize("duplicate", ['"a":1,"a":2', '"state":1,"st\\u0061te":2'])
def test_duplicate_keys_cannot_be_hidden_in_nested_objects(duplicate):
    raw = ('{"schema":"' + host.DASHBOARD_RECEIPT_SCHEMA + '","state":"NO_VERIFICADO",'
           '"nested":{' + duplicate + '}}').encode()
    with pytest.raises(ValueError, match="^DASHBOARD_RECEIPT_DUPLICATE_KEY$"):
        host.decode_dashboard_receipt(raw)


@pytest.mark.parametrize("change,reason", [({"schema": "other"}, "SCHEMA_OR_STATE"),
    ({"state": []}, "SCHEMA_OR_STATE"), ({"source_sha": "bad"}, "COORDINATES"),
    ({"attempt": "../unsafe"}, "COORDINATES"), ({"dashboard_cid": 1}, "COORDINATES"),
    ({"read_only": 1}, "PAPER_SAFETY"), ({"read_only": False}, "PAPER_SAFETY"),
    ({"real_orders_sent": False}, "PAPER_SAFETY"), ({"real_orders_sent": 1}, "PAPER_SAFETY")])
def test_verified_state_requires_typed_schema_identity_and_paper_pins(change, reason):
    _, dashboard = evidence()
    with pytest.raises(ValueError, match="^DASHBOARD_RECEIPT_" + reason + "$"):
        host.decode_dashboard_receipt(json.dumps(dashboard | change).encode())


def test_oversize_reader_is_bounded_and_cli_retains_explicit_diagnostic(tmp_path, monkeypatch):
    class LimitedRead(io.BytesIO):
        def read(self, count):
            assert count == host.DASHBOARD_RECEIPT_MAX_BYTES + 1
            return super().read(count)

    class FixturePath:
        def open(self, mode):
            assert mode == "rb"
            return LimitedRead(b"x" * (host.DASHBOARD_RECEIPT_MAX_BYTES + 500))

    decoded = host.read_local_dashboard_receipt(FixturePath())
    assert decoded["receipt_decode_error"] == "DASHBOARD_RECEIPT_OVERSIZE"
    runtime, _ = evidence()
    path, dashboard_path = tmp_path / "runtime.json", tmp_path / "dashboard.json"
    path.write_text(json.dumps(runtime))
    dashboard_path.write_bytes(b"x" * (host.DASHBOARD_RECEIPT_MAX_BYTES + 1))
    code, audited = run_audit(monkeypatch, path, dashboard_path)
    assert code == 1
    assert audited["deployment_phases"]["integral_audit"]["diagnostics"] == {
        "dashboard_receipt": "DASHBOARD_RECEIPT_OVERSIZE"}


@pytest.mark.parametrize("raw,reason", [(b"{invalid}", "INVALID_JSON"), (b"[]", "NOT_OBJECT"),
    (b'{"state":1,"state":2}', "DUPLICATE_KEY")])
def test_bad_local_receipts_keep_fixed_reasons_without_raw_payload(tmp_path, raw, reason):
    path = tmp_path / "browser.json"
    path.write_bytes(raw)
    assert host.read_local_dashboard_receipt(path) == {"schema": host.DASHBOARD_RECEIPT_SCHEMA,
        "state": "NO_VERIFICADO", "receipt_decode_error": "DASHBOARD_RECEIPT_" + reason}


def test_writer_records_small_explicit_failure_instead_of_a_false_pass(tmp_path):
    _, dashboard = evidence()
    dashboard["oversized_fixture"] = "x" * host.DASHBOARD_RECEIPT_MAX_BYTES
    path = tmp_path / "browser.json"
    output = browser.write_receipt(path, dashboard)
    assert output == {"schema": host.DASHBOARD_RECEIPT_SCHEMA, "state": "NO_VERIFICADO",
                      "reason": "DASHBOARD_RECEIPT_OVERSIZE"}
    assert path.stat().st_size < 256
    assert host.read_local_dashboard_receipt(path) == output


def test_writer_rejects_nonserializable_or_nonfinite_proofs(tmp_path):
    _, dashboard = evidence()
    dashboard["nested"] = float("inf")
    path = tmp_path / "browser.json"
    assert browser.write_receipt(path, dashboard)["reason"] == "DASHBOARD_RECEIPT_NOT_SERIALIZABLE"


def test_missing_reader_and_nonbyte_decoder_inputs_fail_explicitly(tmp_path):
    assert host.read_local_dashboard_receipt(tmp_path / "missing.json")["receipt_decode_error"] == "DASHBOARD_RECEIPT_UNAVAILABLE"
    with pytest.raises(ValueError, match="^DASHBOARD_RECEIPT_TYPE$"):
        host.decode_dashboard_receipt("{}")
