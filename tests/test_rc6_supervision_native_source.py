"""Fixed-file source diagnostics preserve cause codes without private payloads."""
from contextlib import nullcontext
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import rc6_supervision_readonly as probe


AT = datetime.fromisoformat("2026-12-08T23:00:00+00:00")
REQUEST = {"schema": probe.REQUEST, "slot": "2026-12-08T20-00", "detail": probe.NATIVE_SOURCE_DETAIL,
           "product_sha": "1" * 40, "source_sha": "2" * 40, "source_tree": "3" * 40,
           "image_id": "sha256:" + "4" * 64}


def fund_body():
    return {"schema": "rc6-iol-family-reference-v1", "source": "IOL_REST", "decision_effect": "OBSERVE_ONLY",
        "real_money_authorized": False, "private": "PRIVATE_ENVELOPE_SENTINEL",
        "fci_asset_references": {"IOLCAMA": {"asset": "IOLCAMA", "market": "BCBA", "currency": "ARS",
            "transport": "IOL_REST", "description": "PRIVATE_DESCRIPTION_SENTINEL", "observed_at": AT.isoformat()}},
        "fci_nav_reads": {"IOLCAMA": {"symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS", "stage": "DAILY_BARS",
            "state": "READ_FAILED", "reason": "IOL_FUND_DAILY_BARS_UNVERIFIED", "attempted_at": AT.isoformat(),
            "http_status": 200, "response_sha256": "a" * 64, "body": "PRIVATE_WIRE_SENTINEL"}},
        "fci_nav_histories": {"IOLCAMA": {"schema": "rc6.fci.daily-nav-history.v2", "source": "IOL_REST",
            "symbol": "IOLCAMA", "market": "BCBA", "currency": "ARS", "last_read_state": "BARS_OBSERVED",
            "last_read_at": AT.isoformat(), "last_read_bar_count": 1, "last_response_sha256": "a" * 64,
            "requested_from": "2026-11-28", "requested_to": "2026-12-07",
            "marks": {"2026-12-07": {"nav": "PRIVATE_PRICE_SENTINEL", "known_at": AT.isoformat()}}}}}


def eod_body():
    return {"schema": "rc6.iol.daily-eod.receipt.v1", "source": "IOL_REST", "session": "2026-12-04",
        "coverage_state": "PARTIAL", "required_native_series": 2, "verified_native_series": 1,
        "known_at": AT.isoformat(), "source_sha": "2" * 40, "receipt_sha256": "b" * 64,
        "targets": {"GGAL|BCBA": {"symbol": "GGAL", "market": "BCBA", "required": True,
            "keys": [["GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"]]},
            "YPFD|BCBA": {"symbol": "YPFD", "market": "BCBA", "required": True,
            "keys": [["YPFD", "ACCIONES", "BYMA", "ARS", "A-24HS"]]}},
        "entries": {"GGAL|BCBA": {"state": "NATIVE_BAR_OBSERVED", "capture_sha256": "c" * 64,
            "last_query_at": AT.isoformat(), "capture": {"schema": "rc6.iol.daily-eod.capture.v1", "symbol": "GGAL",
                "market": "BCBA", "type": "ACCIONES", "currency": "ARS", "session": "2026-12-04",
                "known_at": AT.isoformat(), "state": "NATIVE_BAR_OBSERVED", "response_sha256": "d" * 64,
                "bar": {"close": "PRIVATE_CLOSE_SENTINEL", "provider_bar_at": "2026-12-04T21:00:00+00:00"},
                "raw": "PRIVATE_CAPTURE_SENTINEL"}},
            "YPFD|BCBA": {"state": "HOLD", "reason": "IOL_GATEWAY_MARKET_PAYLOAD_INVALID", "last_query_at": AT.isoformat(),
                "retry_after": "2026-12-08T23:30:00+00:00", "private": "PRIVATE_EXCEPTION_SENTINEL"}},
        "reason_counts": {"IOL_GATEWAY_MARKET_PAYLOAD_INVALID": 1}}


def test_fund_diagnostic_keeps_exact_read_cause_and_native_dates_without_prices():
    result = probe.native_fund_source_state(fund_body())
    row = result["symbols"][0]
    assert result["symbol_count"] == 1 and not result["truncated"]
    assert row["read"]["reason"] == "IOL_FUND_DAILY_BARS_UNVERIFIED"
    assert row["read"]["state"] == "READ_FAILED" and row["read"]["stage"] == "DAILY_BARS"
    assert row["read"]["http_status"] == 200 and row["read"]["response_sha256"] == "a" * 64
    assert row["asset_present"] and row["history_present"] and row["read_present"]
    assert row["history"]["nav_dates"] == ["2026-12-07"] and row["history"]["nav_date_count"] == 1
    assert row["history"]["schema"] == "rc6.fci.daily-nav-history.v2"
    assert "PRIVATE_" not in json.dumps(result)


def test_eod_diagnostic_keeps_failed_and_observed_series_but_only_bar_field_names():
    result = probe.native_eod_source_state(eod_body())
    ggal, ypfd = result["entries"]
    assert result["entry_count"] == result["native_series_count"] == 2
    assert ggal["capture_present"] and ggal["capture"]["bar_fields_present"] == ["close", "provider_bar_at"]
    assert ggal["capture"]["provider_bar_at"] == "2026-12-04T21:00:00+00:00"
    assert ggal["identities"] == [("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")]
    assert ypfd["reason"] == "IOL_GATEWAY_MARKET_PAYLOAD_INVALID" and not ypfd["capture_present"]
    assert ypfd["retry_after"] == "2026-12-08T23:30:00+00:00"
    assert "PRIVATE_" not in json.dumps(result)


def test_missing_maps_and_history_are_explicit_and_never_fabricate_a_nav():
    body = fund_body()
    body["fci_nav_histories"] = {}
    result = probe.native_fund_source_state(body)
    row = result["symbols"][0]
    assert row["history_present"] is False and row["history"]["nav_dates"] == []
    assert row["read"]["reason"] == "IOL_FUND_DAILY_BARS_UNVERIFIED"


def test_source_row_caps_are_explicit_without_losing_total_denominator():
    fund = {"fci_asset_references": {f"F{i:03}": {} for i in range(65)}}
    f = probe.native_fund_source_state(fund)
    assert len(f["symbols"]) == 64 and f["symbol_count"] == 65 and f["truncated"]
    eod = {"targets": {f"F{i:03}|BCBA": {} for i in range(65)}}
    e = probe.native_eod_source_state(eod)
    assert len(e["entries"]) == 64 and e["native_series_count"] == 65 and e["truncated"]
    with pytest.raises(ValueError, match="NATIVE_FCI_SYMBOL_BUDGET"):
        probe.native_fund_source_state({"fci_nav_reads": {str(i): {} for i in range(257)}})


def test_subscriptions_are_scoped_even_when_the_reference_has_more_than_256_reads():
    body = fund_body()
    body["fci_nav_reads"].update({f"F{i:03}": {} for i in range(257)})
    result = probe.native_fund_source_state(body, {"IOLCAMA": "2026-12-07", "MISSING": "2026-12-07"})
    first, missing = result["symbols"]
    assert result["map_counts"]["fci_nav_reads"] == 258
    assert first["required_mark"] == {"valuation_date": "2026-12-07", "present_in_source": True,
                                      "known_at": AT.isoformat()}
    assert not missing["required_mark"]["present_in_source"]
    assert "PRIVATE_" not in json.dumps(result)


def test_capture_request_requires_a_bounded_same_session_window():
    window = ["2026-12-09T16:12:04-03:00", "2026-12-09T16:12:16-03:00"]
    request = REQUEST | {"session_gate_evidence": True, "decision_window": window}
    standard = {key: REQUEST[key] for key in ("schema", "slot")}
    probe.native_source_request(request, standard)
    for end in ("2026-12-09T16:13:15-03:00", "2026-12-09T16:12:04-03:00", "2026-12-09T16:12:16"):
        with pytest.raises(ValueError, match="DECISION_WINDOW_INVALID"):
            probe.native_source_request(request | {"decision_window": [window[0], end]}, standard)


def test_daily_technical_projects_only_status_clock_and_release_metadata():
    body = {"schema_version": 4, "source": "rc6-validation-projection-worker", "audit_kind": "DAILY_READ_ONLY",
        "generated_at": AT.isoformat(), "ledger_status": "EMPTY", "real_money_state": "BLOCKED",
        "release": {"candidate_sha": "2" * 40, "candidate_tree_sha": "3" * 40, "deployment_sha": "1" * 40,
            "image_id": REQUEST["image_id"], "download_receipt_sha256": "e" * 64, "secret": "PRIVATE_RELEASE_SENTINEL"},
        "milestones": {"M0": {"state": "YELLOW", "evidence_state": "CURRENT", "evaluated_at": AT.isoformat(),
            "detail": "PRIVATE_DETAIL_SENTINEL", "criteria_evidence": {"x": {}}, "context_evidence": {}},
            "PRIVATE_MILESTONE_SENTINEL": {"state": "GREEN"}}}
    result = probe.native_technical_source_state(body)
    assert result["release"]["image_id"] == REQUEST["image_id"]
    assert result["milestones"]["M0"]["criteria_count"] == 1
    assert list(result["milestones"]) == ["M0"] and "PRIVATE_" not in json.dumps(result)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "oversize", "array"])
def test_fixed_file_reader_refuses_alias_type_and_budget(tmp_path, kind):
    path = tmp_path / "fixed.json"
    if kind == "symlink":
        path.symlink_to(tmp_path / "missing")
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.write_text("[]" if kind == "array" else json.dumps({"data": "x" * (200 if kind == "oversize" else 0)}))
        if kind == "hardlink":
            os.link(path, tmp_path / "second.json")
    with pytest.raises(ValueError, match="NATIVE_SOURCE_ALIAS|NATIVE_SOURCE_NOT_REGULAR|NATIVE_SOURCE_READ_BUDGET|NATIVE_SOURCE_OBJECT_REQUIRED"):
        probe.native_source_file(path, 128)


def test_fixed_file_reader_hashes_exact_bytes_and_does_not_rewrite(tmp_path):
    path = tmp_path / "fixed.json"
    original = b'{"source":"IOL_REST"}\n'
    path.write_bytes(original)
    before = path.stat()
    body, meta = probe.native_source_file(path, 128)
    assert body == {"source": "IOL_REST"} and meta["sha256"] == sha256(original).hexdigest()
    assert meta["bytes"] == len(original) and meta["stable_during_sample"]
    assert path.read_bytes() == original and path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.parametrize("bad", [{"path": "/private"}, {"detail": "LOCK_CUSTODY_READONLY"}, {"source_sha": "bad"}, {"image_id": "bad"}])
def test_native_request_rejects_dynamic_paths_and_wrong_coordinates(bad):
    with pytest.raises(ValueError, match="NATIVE_SOURCE_REQUEST_INVALID"):
        probe.native_source_request(REQUEST | bad, {"schema": probe.REQUEST, "slot": REQUEST["slot"]})


def test_profile_request_keeps_source_only_trigger_and_no_browser(monkeypatch, tmp_path):
    path = tmp_path / "ops/supervision/requests/2026-12-08T20-00.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(REQUEST))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe.subprocess, "check_output", lambda *a, **k: "A\tops/supervision/requests/2026-12-08T20-00.json\n")
    assert probe.request_slot(AT)[1:] == ("22", REQUEST)
    parsed = yaml.load((Path(__file__).resolve().parents[1] / ".github/workflows/rc6-supervision-readonly.yml").read_text(), Loader=yaml.BaseLoader)
    assert parsed["on"] == {"push": {"branches": ["audit/rc6-session-census-20261203"], "paths": ["ops/supervision/requests/*.json"]}}
    assert parsed["concurrency"] == {"group": "rc6-unified-paper-deploy", "cancel-in-progress": "false"}
    steps = [row for row in parsed["jobs"]["sample"]["steps"] if row.get("name") in {
        "Check out the product renderer at the audited SHA", "Compare the authenticated dashboard with the SQL receipt", "Preserve the authenticated browser receipt"}]
    assert len(steps) == 3 and all(probe.NATIVE_SOURCE_DETAIL in row["if"] for row in steps)


@pytest.mark.parametrize("drift", [None, "deployment_sha", "source_sha", "source_tree", "image_id", "database"])
def test_source_diagnostic_binds_installed_coordinates_before_any_source_read(monkeypatch, tmp_path, drift):
    import cg_paper_workspace as workspace
    from scripts import porota_rootless_host as host
    from scripts import porota_rootless_jobs as jobs
    database = {"device": 1, "inode": 2, "dataset_sha256": "5" * 64, "paper_mode": "PRODUCTION_PAPER", "real_orders_sent": 0}
    current = {"deployment_sha": REQUEST["product_sha"], "source_sha": REQUEST["source_sha"], "source_tree": REQUEST["source_tree"],
        "image_id": REQUEST["image_id"], "attempt": "test", "database": database, "health": {"orders_guard": "BLOCKED"}}
    if drift: current[drift] = "bad"
    calls = []
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(probe, "locate_installed_source", lambda: (REQUEST["source_sha"], tmp_path))
    monkeypatch.setattr(host.Identity, "current", lambda: SimpleNamespace())
    monkeypatch.setattr(host, "database_snapshot", lambda path: dict(database))
    monkeypatch.setattr(host, "no_alias", lambda path: path)
    monkeypatch.setattr(jobs, "scheduler_lock", lambda identity: nullcontext())
    monkeypatch.setattr(jobs, "verified_host", lambda *a: (None, current, None))
    monkeypatch.setattr(workspace, "artifact_root", lambda path: tmp_path / "artifacts")
    def read(path, ceiling):
        calls.append((path, ceiling))
        return {}, {"state": "OBSERVED", "sha256": "a" * 64}
    monkeypatch.setattr(probe, "native_source_file", read)
    if drift:
        with pytest.raises(ValueError, match="NATIVE_SOURCE_INSTALLED_RELEASE_MISMATCH|PAPER_DATABASE_SAFETY"):
            probe.native_source_diagnostic("a" * 40, "b" * 40, REQUEST["slot"], REQUEST)
        assert not calls
    else:
        receipt = probe.native_source_diagnostic("a" * 40, "b" * 40, REQUEST["slot"], REQUEST)
        assert [path.relative_to(tmp_path).as_posix() for path, _ in calls] == [
            "data/market/iol_family_reference_latest.json", "artifacts/iol_daily_eod_latest.json", "data/validation/validation_milestones_compact_rc6.json",
            "data/scheduler/systemd_timers.json",
            "artifacts/reports/rc6_paper_retrospective_latest.json", "artifacts/reports/scalping_retrospective_latest.json"]
        assert receipt["native_source_state"]["scheduler_runtime"]["file"] == {
            "state": "NO_VERIFICADO", "reason": "NATIVE_SCHEDULER_INSTALLATION_UNVERIFIED"
        }
        assert [ceiling for _, ceiling in calls] == [8*1024**2, 4*1024**2, 256*1024, 256*1024, 8*1024**2, 16*1024**2]
        assert receipt["read_only"] and receipt["real_orders_sent"] == receipt["real_orders_sent_after"] == 0
        assert receipt["native_source_state"]["prices_exported"] is False
        assert len(json.dumps(receipt).encode()) < probe.NATIVE_SOURCE_BYTES


def test_transport_checks_scope_and_limits_before_preserving_receipt(monkeypatch, tmp_path):
    from scripts import porota_actions_host as host
    product, tree, output = "a" * 40, "b" * 40, tmp_path / "receipt.json"
    receipt = {"schema": probe.SCHEMA, "slot": REQUEST["slot"], "state": "OBSERVED",
        **{key: REQUEST[key] for key in ("product_sha", "source_sha", "source_tree", "image_id")},
        "requested_product_sha": product, "requested_source_tree": tree, "read_only": True, "ppi_watch_queried": False,
        "orders_guard": "BLOCKED", "real_orders_sent": 0, "real_orders_sent_after": 0, "host_db_writes": 0, "browser_used": False,
        "provider_requests_generated": 0, "native_source_state": {"scope": probe.NATIVE_SOURCE_DETAIL,
            "raw_provider_payload_exported": False, "prices_exported": False}}
    calls = []
    def transport(ssh, args, **options):
        calls.append((args, options))
        return SimpleNamespace(returncode=0, stdout=json.dumps(receipt).encode())
    monkeypatch.setattr(host, "connection", lambda env: nullcontext(([], [], "unused")))
    monkeypatch.setattr(host, "ssh_run", transport)
    monkeypatch.setattr(probe, "request_slot", lambda at: (REQUEST["slot"], "22", REQUEST))
    monkeypatch.setattr(probe.sys, "argv", ["probe", product, tree, str(output)])
    assert probe.main() == 0
    assert calls[0][0][:3] == ("/usr/bin/timeout", "--kill-after=1s", "15s") and calls[0][1]["timeout"] == 20
    assert json.loads(output.read_text())["audit_script_sha256"]


def normalization():
    return {"schema": "rc6.iol.daily-normalization-diagnostic.v1",
        "specific_validation_reason": "IOL_DAILY_BAR_DATETIME_EPOCH_MISMATCH",
        "hash_scope": "CANONICAL_DECODED_DAILY_RESPONSE", "response_sha256": "f" * 64,
        "row_count": 4, "declared_row_count": 4,
        "root_field_types": {"bars": "ARRAY", "symbol": "STRING", "private": "PRIVATE_TYPE_SENTINEL"},
        "first_bar_field_types": {"timestamp": "INTEGER", "datetime": "STRING", "close": "FLOAT", "private": "PRIVATE_TYPE_SENTINEL"},
        "clock_flags": {"clock_profile": "LEGACY_TIMESTAMP_DATETIME", "datetime_has_timezone": True,
            "datetime_matches_epoch": False, "epoch_aliases_agree": True, "close_finite_positive": True,
            "zero_high": False, "private": "PRIVATE_FLAG_SENTINEL"},
        "raw": "PRIVATE_RAW_BODY_SENTINEL", "exception": "PRIVATE_EXCEPTION_SENTINEL"}


def test_native_assets_are_sampled_before_the_alias_prefix_that_formerly_hid_iolcama():
    body = fund_body()
    body["fci_nav_reads"].update({f"AAA.{i:03}": {"stage": "ASSET_INFO", "state": "SYMBOL_NOT_FOUND"}
                                 for i in range(80)})
    result = probe.native_fund_source_state(body)
    assert result["symbol_count"] == 81 and result["truncated"]
    assert len(result["symbols"]) == 64 and result["symbols"][0]["symbol"] == "IOLCAMA"
    assert result["native_asset_symbols"] == result["native_asset_symbols_returned"] == 1
    assert result["native_asset_symbols_omitted"] == 0
    assert result["sample_order"] == "NATIVE_IOL_ASSET_REFERENCES_THEN_OTHER_SYMBOLS"


def test_normalization_policy_and_diagnostic_survive_fci_and_eod_projection_without_values():
    body = fund_body()
    body["fci_nav_reads"]["IOLCAMA"].update(normalization_policy="rc6.iol.daily-bar-clock.v2", normalization_diagnostic=normalization())
    fci = probe.native_fund_source_state(body)["symbols"][0]["read"]
    eod = eod_body()
    eod["entries"]["YPFD|BCBA"].update(normalization_policy="rc6.iol.daily-bar-clock.v2", normalization_diagnostic=normalization())
    entry = probe.native_eod_source_state(eod)["entries"][1]
    assert fci["normalization_policy"] == entry["normalization_policy"] == "rc6.iol.daily-bar-clock.v2"
    assert fci["normalization_diagnostic"] == entry["normalization_diagnostic"]
    diagnostic = fci["normalization_diagnostic"]
    assert diagnostic["row_count"] == 4 and diagnostic["response_sha256"] == "f" * 64
    assert diagnostic["clock_flags"]["datetime_matches_epoch"] is False
    assert diagnostic["first_bar_field_types"]["timestamp"] == "INTEGER"
    assert "PRIVATE_" not in json.dumps(diagnostic)
    assert set(diagnostic["first_bar_field_types"]) == {"timestamp", "datetime", "close"}


def test_daily_window_and_duplicate_diagnostics_leave_only_dates_and_counts():
    layout = {"scanned_rows": 3, "invalid_clock_rows": 0, "unique_native_dates": 2, "truncated": False,
              "dates": [{"valuation_date": "2026-12-04", "rows": 2, "unique_source_clocks": 2,
                         "distinct_nav_values": 1, "distinct_ohlcv_values": 1, "close": "PRIVATE_PRICE"}]}
    diagnostic = probe.native_normalization_state(normalization() | {"bar_layout": layout})
    assert diagnostic["bar_layout"]["dates"] == [
        {"valuation_date": "2026-12-04", "rows": 2, "unique_source_clocks": 2,
         "distinct_nav_values": 1, "distinct_ohlcv_values": 1}]
    assert diagnostic["bar_layout"]["scanned_rows"] == 3
    selection = {"schema": "rc6.iol.daily-window-selection.v1", "policy": "rc6.iol.daily-bar-clock.v3",
                 "raw_rows": 3, "in_window_rows": 2, "outside_window_rows": 1,
                 "unique_selected_dates": 1, "equivalent_rows_coalesced": 1, "bar": "PRIVATE_PAYLOAD"}
    output = probe.native_daily_selection_state(selection)
    assert output["in_window_rows"] == 2 and output["equivalent_rows_coalesced"] == 1
    assert "PRIVATE_" not in json.dumps([output, diagnostic])


def test_learning_report_summary_keeps_state_cause_cursor_and_hash_binding_without_ledgers():
    body = {"schema": "rc6.scalping-retrospective.v1", "algorithm": "rc6.scalping-retained-audit.v2",
        "source": "RETAINED_NATIVE_PAPER_SQLITE", "state": "PARTIAL", "reason": "SCALPING_RECORDED_READ_BUDGET",
        "known_at": AT.isoformat(), "source_cutoff_at": AT.isoformat(), "paper_dataset_id": "PRIVATE_DATASET_SENTINEL",
        "release_sha": "2" * 40, "capture_release_sha": "1" * 40, "processing_module_sha256": "a" * 64,
        "real_orders_sent": 0, "coverage": {"candidate_source_rows": 100001, "candidate_rows_scanned": 50000,
            "all_retained_rows_scanned": False, "captured_cycle_manifest": "b" * 64,
            "continuation": {"stage": "CANDIDATES", "run_id": 8, "candidate_cursor": 50000, "resumable": True,
                             "raw": "PRIVATE_CURSOR_SENTINEL"}},
        "counts": {"candidate_rows": 50000, "private_account": 123},
        "issues": {"ROW_OR_TIME_BUDGET": 1, "PRIVATE_ISSUE_SENTINEL": 17},
        "totals": {"unreconciled_spot_positions": 0, "spot_realized_net_by_currency": {"ARS": "PRIVATE_MONEY_SENTINEL"}},
        "candidate_records": [{"private": "PRIVATE_CANDIDATE_SENTINEL"}], "operations": [{"private": "PRIVATE_TICKET_SENTINEL"}]}
    result = probe.native_learning_report_state(body)
    assert result["state"] == "PARTIAL" and result["reason"] == body["reason"]
    assert result["release_sha"] == "2" * 40 and result["processing_module_sha256"] == "a" * 64
    assert result["dataset_sha256"] == sha256(body["paper_dataset_id"].encode()).hexdigest()
    assert result["coverage"]["continuation"] == {"stage": "CANDIDATES", "run_id": 8, "candidate_cursor": 50000, "resumable": True}
    assert result["counts"] == {"candidate_rows": 50000} and result["issues"] == {"ROW_OR_TIME_BUDGET": 1}
    assert result["totals"] == {"unreconciled_spot_positions": 0}
    assert "PRIVATE_" not in json.dumps(result)
