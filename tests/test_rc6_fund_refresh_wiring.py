"""The existing source job separates dated fund obligations from spot hours."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from scripts import rc6_iol_observation_collect as collector
from scripts import rc6_source_cycle_dispatch as dispatch


HOLIDAY = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)


def test_no_daily_obligation_never_authenticates():
    output = io.StringIO()
    with patch.object(collector.family_reference, "fund_daily_read_due", return_value={"due":False,"status":"NOT_DUE","reason":"FCI_NATIVE_VALUATION_RETAINED_OR_RETRY_PENDING"}), \
         patch.object(collector, "IOLGatewayReferenceClient") as client, redirect_stdout(output):
        assert collector.collect_funds(now=HOLIDAY, max_steps=64) == 0
    client.assert_not_called()
    assert output.getvalue().startswith("IOL_FUND_COLLECTION=NOT_DUE CALLS=0 OAUTH=0 STEPS=0 OBSERVED=0 ")
    assert "REMAINING=0" in output.getvalue()


def test_closed_spot_only_reads_due_fund_and_respects_budget():
    client = SimpleNamespace(owner_status=Mock(), calls_total=2, calls_oauth=0)
    output = io.StringIO()
    with patch.object(collector.family_reference, "fund_daily_read_due", return_value={"due":True,"status":"DUE","reason":"FCI_NATIVE_IDENTITY_OR_VALUATION_DUE"}), \
         patch.object(collector.family_reference, "collect", return_value={"fci_collection": {"state": "DEFERRED"}}) as collect, \
         patch.object(collector, "IOLGatewayReferenceClient", return_value=client), \
         patch.object(collector, "run_batch") as spots, redirect_stdout(output):
        assert collector.collect_funds(now=HOLIDAY, max_steps=64) == 0
    assert collect.call_count == 1
    assert collect.call_args.kwargs["funds_only"] is True
    assert collect.call_args.kwargs["now"] == HOLIDAY
    spots.assert_not_called()
    assert output.getvalue().startswith("IOL_FUND_COLLECTION=DEFERRED ")


def test_fund_warmup_has_no_unbounded_override():
    for value in (0, 65, True, "51"):
        with pytest.raises(ValueError, match="FCI_REFRESH_BOUND_INVALID"):
            collector.collect_funds(now=HOLIDAY, max_steps=value)


def test_health_refresh_uses_only_dated_obligations_after_market(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from scripts import porota_rootless_jobs as host

    due = Mock(return_value={"due": True})
    observer = Mock(return_value=SimpleNamespace(returncode=0, stdout="RECEIPT"))
    monkeypatch.setattr(collector.family_reference, "fund_daily_read_due", due)
    monkeypatch.setattr(host, "_observer_iol_job", observer)
    monkeypatch.setattr(host, "fund_collection_receipt", lambda text: {"receipt": text})
    monkeypatch.setattr(dispatch, "source_cycle_lock", lambda path: nullcontext())
    identity = SimpleNamespace(state=tmp_path)
    manager, current = object(), {}
    monkeypatch.setattr(host, "monotonic", lambda: 100.0)
    deadline = 155.0

    assert host.refresh_pending_fund_nav(manager, current, tmp_path, identity,
        now=datetime.fromisoformat("2026-12-11T13:00:00-03:00"), automatic_deadline=deadline) is None
    due.assert_not_called()
    observer.assert_not_called()
    assert host.refresh_pending_fund_nav(manager, current, tmp_path, identity,
        now=datetime.fromisoformat("2026-12-11T19:15:00-03:00"), automatic_deadline=deadline) == {"receipt": "RECEIPT"}
    assert due.call_args.kwargs["pending_only"] is True
    observer.assert_called_once_with(manager, current,
        ("--funds-only", "--pending-funds-only", "--max-fund-steps", "8"),
        timeout=45, automatic_deadline=deadline)


def test_production_warmup_replans_two_funds_after_actual_native_receipt_clock():
    clock = [HOLIDAY]
    observed = []
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]
    def plan(**kwargs):
        assert not observed or kwargs["now"] >= observed[-1]
        return {"due": len(observed) < 2, "status": "DUE" if len(observed) < 2 else "NOT_DUE",
                "reason": "FCI_NATIVE_VALUATION_RETAINED_OR_RETRY_PENDING"}
    def collect(*args, **kwargs):
        assert kwargs["now"] is None  # Production source captures post-GET time.
        clock[0] += timedelta(seconds=2)
        observed.append(clock[0])
        return {"fci_collection": {"state": "OBSERVED", "symbol": "FCI" + str(len(observed))},
                "fci_nav_histories": {"FCI" + str(len(observed)): {"last_read_bar_count": 1}}}
    client = SimpleNamespace(owner_status=Mock(), calls_total=4, calls_oauth=0)
    output = io.StringIO()
    with patch.object(collector, "datetime", Clock), patch.object(collector.family_reference, "fund_daily_read_due", side_effect=plan), \
         patch.object(collector.family_reference, "collect", side_effect=collect), \
         patch.object(collector, "IOLGatewayReferenceClient", return_value=client), redirect_stdout(output):
        assert collector.collect_funds(max_steps=64) == 0
    assert len(observed) == 2 and "STEPS=2 OBSERVED=2 UNAVAILABLE=0 NAV_VALUES=2 REMAINING=0" in output.getvalue()


def test_absent_gateway_is_typed_unavailable_without_claiming_cache_update():
    from scripts.porota_rootless_jobs import fund_collection_receipt
    output = io.StringIO()
    client = SimpleNamespace(owner_status=Mock(side_effect=collector.SharedFeedUnavailable("offline")), calls_total=0, calls_oauth=0)
    with patch.object(collector.family_reference, "fund_daily_read_due", return_value={"due":True}), \
         patch.object(collector, "IOLGatewayReferenceClient", return_value=client), redirect_stdout(output):
        assert collector.collect_funds(now=HOLIDAY) == 0
    result = fund_collection_receipt(output.getvalue())
    assert result["state"] == "UNAVAILABLE" and result["observed"] == result["steps"] == 0


def test_holiday_dispatch_reuses_fund_runner_without_other_sources(tmp_path):
    market = tmp_path / "market"
    market.mkdir()
    runner = Mock(side_effect=AssertionError("spot/public/evidence called"))

    def funds(*, timeout):
        assert timeout == 110
        (market / "iol_family_reference_latest.json").write_text('{"fci_asset_references":{}}')
        return SimpleNamespace(returncode=0,
            stdout=f"IOL_FUND_COLLECTION=UPDATED CALLS=2 OAUTH=0 STEPS=1 OBSERVED=1 UNAVAILABLE=0 NAV_VALUES=1 "
                   f"REMAINING=0 REASON=FCI_NATIVE_STEP_OBSERVED CHECKED_AT={HOLIDAY.isoformat()}\n")

    with patch("rc6_iol_family_reference.funds_reference_due", return_value=True), \
         patch.object(dispatch, "_paper_zero") as paper:
        result = dispatch.run_cycle(now=HOLIDAY, db=tmp_path / "source.db", market_root=market,
                    lock=tmp_path / "source.lock", runner=runner, funds_runner=funds,
                    release_database={"test": "same identity"},
                    environment={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"})
    assert result["status"] == "COMPLETE"
    assert result["stages"] == {"fci": "OK"}
    assert result["real_orders_sent"] == 0
    paper.assert_called_once()
    runner.assert_not_called()
    assert not (market / "rc6_source_cycle_dispatch_state.json").exists()


def test_old_file_cannot_credit_fund_publication(tmp_path):
    market = tmp_path / "market"
    market.mkdir()
    (market / "iol_family_reference_latest.json").write_text("{}")
    with patch("rc6_iol_family_reference.funds_reference_due", return_value=True), \
         patch.object(dispatch, "_paper_zero"):
        result = dispatch.run_cycle(now=HOLIDAY, db=tmp_path / "source.db", market_root=market,
                    lock=tmp_path / "source.lock",
                    funds_runner=lambda **kw: SimpleNamespace(returncode=0,
                        stdout="IOL_FUND_COLLECTION=UPDATED CALLS=2 OAUTH=0 STEPS=1\n"),
                    environment={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"})
    assert result["status"] == "DEGRADED"
    assert result["stages"] == {"fci": "OUTPUT_NOT_REPUBLISHED"}


@pytest.mark.parametrize("source_state,wire_calls,observed,nav_values,republished,status,stage", [
    ("DEFERRED", 0, 0, 0, True, "DEGRADED", "SOURCE_DEFERRED"),
    ("DEFERRED", 0, 0, 0, False, "DEGRADED", "OUTPUT_NOT_REPUBLISHED"),
    ("UPDATED", 2, 1, 0, True, "COMPLETE", "OBSERVED_NO_NAV"),
    ("UPDATED", 2, 1, 3, True, "COMPLETE", "OK"),
    ("UPDATED", 0, 1, 3, True, "DEGRADED", "SOURCE_EFFECT_UNVERIFIED"),
])
def test_fund_dispatch_reports_wire_calls_and_nav_separately_from_publication(
        tmp_path, source_state, wire_calls, observed, nav_values, republished, status, stage):
    market = tmp_path / "market"
    market.mkdir()
    output = market / "iol_family_reference_latest.json"
    output.write_text('{"collection_scope":"FAMILY_ROTATION"}')
    other_sources = Mock(side_effect=AssertionError("spot/public/evidence called"))
    reason = "FCI_NATIVE_STEP_OBSERVED" if source_state == "UPDATED" else "IOL_GATEWAY_SOURCE_CYCLE_BUDGET_EXHAUSTED"
    marker = (f"IOL_FUND_COLLECTION={source_state} CALLS={wire_calls} OAUTH=0 STEPS=1 "
              f"OBSERVED={observed} UNAVAILABLE=0 NAV_VALUES={nav_values} REMAINING=1 "
              f"REASON={reason} CHECKED_AT={HOLIDAY.isoformat()}\n")

    def run_funds(*, timeout):
        if republished:
            staged = market / "reference.tmp"
            staged.write_text('{"collection_scope":"FCI_ONLY"}')
            staged.replace(output)
        return SimpleNamespace(returncode=0, stdout=marker)

    funds_runner = Mock(side_effect=run_funds)
    with patch("rc6_iol_family_reference.funds_reference_due", return_value=True), \
         patch.object(dispatch, "_paper_zero"):
        result = dispatch.run_cycle(now=HOLIDAY, db=tmp_path / "source.db", market_root=market,
            lock=tmp_path / "source.lock", runner=other_sources, funds_runner=funds_runner,
            environment={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"})
    assert result["status"] == status
    assert result["stages"] == {"fci": stage}
    assert result["fci_effects"] == {"wire_calls": wire_calls, "oauth_calls": 0, "market_calls": wire_calls,
        "steps": 1, "observed": observed, "unavailable": 0, "nav_values": nav_values, "remaining": 1}
    assert result["real_orders_sent"] == 0
    funds_runner.assert_called_once_with(timeout=110)
    other_sources.assert_not_called()


@pytest.mark.parametrize("field,first,last,diagnostic", [
    ("CALLS", "0", "2", "wire_calls"),
    ("CALLS", "2", "0", "wire_calls"),
    ("CALLS", "2", "2", "wire_calls"),
    ("OAUTH", "2", "0", "oauth_calls"),
    ("NAV_VALUES", "0", "1", "nav_values"),
    ("NAV_VALUES", "1", "0", "nav_values"),
])
def test_fund_dispatch_duplicate_effect_never_certifies_observation(tmp_path, field, first, last, diagnostic):
    market = tmp_path / "market"
    market.mkdir()
    output = market / "iol_family_reference_latest.json"
    other_sources = Mock(side_effect=AssertionError("spot/public/evidence called"))
    fields = {"CALLS": "2", "OAUTH": "0", "STEPS": "1", "OBSERVED": "1",
              "UNAVAILABLE": "0", "NAV_VALUES": "1", "REMAINING": "0"}
    fields[field] = first
    marker = ("IOL_FUND_COLLECTION=UPDATED " +
              " ".join(f"{k}={v}" for k, v in fields.items()) +
              f" {field}={last} REASON=FCI_NATIVE_STEP_OBSERVED CHECKED_AT={HOLIDAY.isoformat()}\n")

    def funds(*, timeout):
        assert timeout == 110
        output.write_text('{"collection_scope":"FCI_ONLY"}')
        return SimpleNamespace(returncode=0, stdout=marker)

    with patch("rc6_iol_family_reference.funds_reference_due", return_value=True), \
         patch.object(dispatch, "_paper_zero"):
        result = dispatch.run_cycle(now=HOLIDAY, db=tmp_path / "source.db", market_root=market,
            lock=tmp_path / "source.lock", runner=other_sources, funds_runner=funds,
            environment={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"})
    assert result["status"] == "DEGRADED"
    assert result["stages"] == {"fci": "SOURCE_EFFECT_UNVERIFIED"}
    assert result["fci_effects"][diagnostic] == "NO_VERIFICADO"
    if field in {"CALLS", "OAUTH"}:
        assert result["fci_effects"]["market_calls"] == "NO_VERIFICADO"
    assert result["real_orders_sent"] == 0
    other_sources.assert_not_called()


def test_duplicate_regular_effect_remains_unknown_without_erasing_independent_counts():
    result = dispatch._iol_effects("IOL_OBSERVATION_COLLECTION=COMPLETE "
        "CALLS=4 OAUTH=1 BATCH=2 BATCH_READY=1 BATCH_READY=2 BATCH_FRESH=1")
    assert result["market_calls"] == 3
    assert result["batch_ready"] == "NO_VERIFICADO"
    assert result["batch_symbols"] == 2 and result["batch_provider_fresh"] == 1


@pytest.mark.parametrize("first,second,republished", [
    ("UPDATED", "UNAVAILABLE", True),
    ("UPDATED", "UPDATED", True),
    ("NOT_DUE", "UPDATED", False),
    ("NOT_DUE", "NOT_DUE", False),
    ("DEFERRED", "UPDATED", True),
])
def test_fund_dispatch_duplicate_status_is_not_a_receipt(tmp_path, first, second, republished):
    market = tmp_path / "market"
    market.mkdir()
    output = market / "iol_family_reference_latest.json"
    wire, steps = (0, 0) if first == "NOT_DUE" else (2, 1)
    marker = (f"IOL_FUND_COLLECTION={first} CALLS={wire} OAUTH=0 STEPS={steps} OBSERVED={steps} "
              f"UNAVAILABLE=0 NAV_VALUES={steps} REMAINING=0 IOL_FUND_COLLECTION={second} "
              f"REASON=FCI_NATIVE_STEP_OBSERVED CHECKED_AT={HOLIDAY.isoformat()}\n")
    def funds(*, timeout):
        assert timeout == 110
        if republished:
            output.write_text('{"collection_scope":"FCI_ONLY"}')
        return SimpleNamespace(returncode=0, stdout=marker)
    other_sources = Mock(side_effect=AssertionError("spot/public/evidence called"))
    with patch("rc6_iol_family_reference.funds_reference_due", return_value=True), \
         patch.object(dispatch, "_paper_zero"):
        result = dispatch.run_cycle(now=HOLIDAY, db=tmp_path / "source.db", market_root=market,
            lock=tmp_path / "source.lock", runner=other_sources, funds_runner=funds,
            environment={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"})
    assert result["status"] == "DEGRADED"
    assert result["stages"] == {"fci": "COLLECTOR_NOT_COMPLETED"}
    assert result["fci_effects"]["market_calls"] == "NO_VERIFICADO"
    assert result["fci_effects"]["nav_values"] == "NO_VERIFICADO"
    assert result["real_orders_sent"] == 0
    other_sources.assert_not_called()


@pytest.mark.parametrize("size,expected,stage", [
    (2048, "COMPLETE", "OK"),
    (2049, "DEGRADED", "COLLECTOR_NOT_COMPLETED"),
])
def test_fund_dispatch_obeys_existing_marker_length_boundary(tmp_path, size, expected, stage):
    market = tmp_path / "market"
    market.mkdir()
    output = market / "iol_family_reference_latest.json"
    marker = ("IOL_FUND_COLLECTION=UPDATED CALLS=2 OAUTH=0 STEPS=1 OBSERVED=1 "
              "UNAVAILABLE=0 NAV_VALUES=1 REMAINING=0 REASON=FCI_NATIVE_STEP_OBSERVED "
              f"CHECKED_AT={HOLIDAY.isoformat()}")
    # Whitespace is already permitted by the marker token protocol; no extra
    # field or counter is added to isolate the existing 2048-char boundary.
    marker = marker.ljust(size)
    assert len(marker) == size
    def funds(*, timeout):
        assert timeout == 110
        output.write_text('{"collection_scope":"FCI_ONLY"}')
        return SimpleNamespace(returncode=0, stdout=marker + "\n")
    other_sources = Mock(side_effect=AssertionError("spot/public/evidence called"))
    with patch("rc6_iol_family_reference.funds_reference_due", return_value=True), \
         patch.object(dispatch, "_paper_zero"):
        result = dispatch.run_cycle(now=HOLIDAY, db=tmp_path / "source.db", market_root=market,
            lock=tmp_path / "source.lock", runner=other_sources, funds_runner=funds,
            environment={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"})
    assert result["status"] == expected
    assert result["stages"] == {"fci": stage}
    assert result["fci_effects"]["market_calls"] == (2 if size == 2048 else "NO_VERIFICADO")
    assert result["real_orders_sent"] == 0
    other_sources.assert_not_called()


@pytest.mark.parametrize("state,republished,status,stage", [
    ("NOT_DUE", False, "NOT_DUE", "NOT_DUE"),
    ("NOT_DUE", True, "DEGRADED", "UNEXPECTED_PUBLICATION"),
    ("UNAVAILABLE", False, "DEGRADED", "SOURCE_UNAVAILABLE"),
])
def test_single_fund_status_retains_existing_non_success_disposition(tmp_path, state, republished, status, stage):
    market = tmp_path / "market"
    market.mkdir()
    output = market / "iol_family_reference_latest.json"
    marker = (f"IOL_FUND_COLLECTION={state} CALLS=0 OAUTH=0 STEPS=0 OBSERVED=0 "
              "UNAVAILABLE=0 NAV_VALUES=0 REMAINING=0 REASON=FCI_NATIVE_VALUATION_RETAINED_OR_RETRY_PENDING "
              f"CHECKED_AT={HOLIDAY.isoformat()}\n")
    def funds(*, timeout):
        assert timeout == 110
        if republished:
            output.write_text('{"collection_scope":"FCI_ONLY"}')
        return SimpleNamespace(returncode=0, stdout=marker)
    other_sources = Mock(side_effect=AssertionError("spot/public/evidence called"))
    with patch("rc6_iol_family_reference.funds_reference_due", return_value=True), \
         patch.object(dispatch, "_paper_zero"):
        result = dispatch.run_cycle(now=HOLIDAY, db=tmp_path / "source.db", market_root=market,
            lock=tmp_path / "source.lock", runner=other_sources, funds_runner=funds,
            environment={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"})
    assert result["status"] == status
    assert result["stages"] == {"fci": stage}
    assert result["real_orders_sent"] == 0
    other_sources.assert_not_called()
