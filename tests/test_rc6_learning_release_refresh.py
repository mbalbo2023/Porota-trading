from datetime import date, datetime, timezone
import inspect
import json

import pytest

from cg_paper_workspace import runtime_store
from scripts import rc6_learning_release_refresh as release


@pytest.fixture
def native(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000")
    monkeypatch.setenv("POROTA_BUILD_SHA", "c" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "d" * 40)
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path / "market"))
    store = runtime_store(path)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET session_state='MARKET_CLOSED'")
        db.execute("DROP INDEX idx_learning_paper_closed")
        db.execute("DROP INDEX idx_learning_equity_clock")
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(release, "datetime", Clock)
    return path, store


def test_release_refresh_migrates_normal_schema_and_uses_current_clock_without_replaying(native, monkeypatch):
    path, store = native
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "1")
    result = release.refresh()
    assert result["source"] == "RC6_RELEASE_EVIDENCE" and result["result"] == "REFRESHED" and result["exit_code"] == 0
    assert result["session"] == "2026-12-04" and result["known_at"] == "2026-12-08T16:00:00.000000+00:00"
    assert result["state"] == "PARTIAL_SCOPE"
    assert result["counterfactual"] == {
        "state": "DEFERRED_NOT_DUE", "reason": "CANONICAL_POSTCLOSE_OWNER_ONLY",
        "calendar_phase_due": False, "calendar_phase_reason": "NON_TRADING_DAY",
        "latest_complete_session": "2026-12-04", "canonical_window_start": "2026-12-09T18:23:00-03:00",
        "mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "source_freshness_renewed": False,
            "analysis_performed": False}
    assert result["monthly"]["revisions"] == {"2026-11": 1, "2026-12": 1}
    assert result["fci"]["state"] == "NO_VERIFICADO" and result["fci"]["native_assets"] is None
    assert release.os.environ["POROTA_RUNTIME_SCHEMA_READY"] == "1"
    assert len(inspect.signature(release.refresh).parameters) == 0
    with store.connect() as db:
        assert {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")} >= {
            "idx_learning_paper_closed", "idx_learning_equity_clock"}
        assert db.execute("SELECT count(*) FROM paper_positions").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0
        assert db.execute("SELECT initial_capital_json FROM paper_workspace").fetchone()[0] == '{"ARS":"1E+3","USD":"0","USD_CCL":"0","USD_MEP":"0"}'


def test_release_refresh_never_initializes_an_absent_or_unsafe_native_account(native, monkeypatch):
    path, store = native
    calls = []
    monkeypatch.setattr(release, "runtime_store", lambda *_: calls.append("init"))
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError, match="LEARNING_RELEASE_PAPER_STATE_UNVERIFIED"):
        release.refresh()
    assert calls == []
    missing = path.with_name("missing.db")
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(missing))
    with pytest.raises(ValueError, match="LEARNING_RELEASE_NATIVE_SOURCE_REQUIRED"):
        release.refresh()
    assert not missing.exists() and calls == []


def test_cli_error_receipt_never_discloses_paths_or_exception_text(native, monkeypatch, capsys):
    monkeypatch.setattr(release, "refresh", lambda: (_ for _ in ()).throw(PermissionError("private account path")))
    assert release.main() == 2
    result = json.loads(capsys.readouterr().out)
    assert result == {"schema": release.SCHEMA, "source": "RC6_RELEASE_EVIDENCE", "state": "BLOCKED",
                      "result": "BLOCKED", "exit_code": 2, "reason": "PERMISSIONERROR"}


def test_fci_summary_reads_received_history_and_preserves_nav_first_knowledge(native, monkeypatch):
    from pathlib import Path
    from rc6_fund_nav_history import market_capture, merge_history
    import rc6_iol_family_reference as source
    path, store = native
    symbol = "IOLCAMA"
    bar_at = datetime(2026, 12, 4, 17, tzinfo=timezone.utc)
    first_at = datetime(2026, 12, 5, 18, tzinfo=timezone.utc)
    retry_at = datetime(2026, 12, 8, 15, tzinfo=timezone.utc)
    asset = {"symbol":symbol, "market":"BCBA", "type":"FCI", "currency":"ARS", "description":"Test fund"}
    raw = {"symbol":symbol, "market":"BCBA", "currency":"ARS", "total_bars":1,
           "bars":[{"timestamp":bar_at.timestamp(), "datetime":bar_at.isoformat(), "close":"1.5"}]}
    first = market_capture(asset, raw, date(2026, 12, 1), date(2026, 12, 4), received_at=first_at)
    empty = market_capture(asset, raw | {"bars":[], "total_bars":0}, date(2026, 12, 1), date(2026, 12, 7), received_at=retry_at)
    history = merge_history(first, empty)
    ref = {"schema":"rc6-iol-family-reference-v1", "source":"IOL_REST", "real_money_authorized":False,
           "decision_effect":"OBSERVE_ONLY", "fci_asset_references":{symbol:{"asset":symbol,"currency":"ARS",
           "market":"BCBA","transport":"IOL_REST","description":"Test fund", "term":"A-24HS", "observed_at":first_at.isoformat()}},
           "fci_nav_histories":{symbol:history},
           "fci_nav_reads":{symbol:{"symbol":symbol, "market":"BCBA", "currency":"ARS",
           "state":history["last_read_state"], "response_sha256":history["last_response_sha256"],
           "attempted_at":history["last_read_at"]}}}
    root = Path(release.os.environ["POROTA_IOL_OBSERVATION_ROOT"])
    root.mkdir()
    (root / "iol_family_reference_latest.json").write_text(json.dumps(ref))
    monkeypatch.setattr(source, "_brief_call", lambda *_: pytest.fail("release metadata attempted a provider call"))
    result = release._fci_metadata(store, datetime(2026, 12, 8, 16, tzinfo=timezone.utc))
    assert (result["native_assets"], result["nav_histories"], result["dated_terms_ready"], result["required_nav_date"]) == (1, 1, 1, "2026-12-04")
    row = result["symbols"][0]
    assert row["nav_freshness"] == "REQUIRED_NAV_AVAILABLE" and row["last_read_state"] == "NO_BARS_RETURNED"
    assert row["nav_known_at"] == first_at.isoformat() and row["last_read_at"] == retry_at.isoformat()
    assert result["native_ars_inputs_verified"] == 1
    assert result["paper_entry_authority"] is False
    native_proof = row["native_paper_source"]
    assert native_proof["provider_bar_at"] == bar_at.isoformat()
    assert native_proof["nav_response_sha256"] == first["last_response_sha256"]
    assert native_proof["terms_source"] == "IOL_PUBLIC_CHANNEL_DATED"
    assert native_proof["redemption_business_days"] in (0, 1, 2)

    # The aggregates alone can still be positive when the source-read receipt
    # belongs to a different symbol. The normal PAPER binding must reject it.
    ref["fci_nav_reads"][symbol]["symbol"] = "ADBARFA"
    (root / "iol_family_reference_latest.json").write_text(json.dumps(ref))
    rejected = release._fci_metadata(store, datetime(2026, 12, 8, 16, tzinfo=timezone.utc))
    assert rejected["dated_terms_ready"] == rejected["required_nav_ready"] == 1
    assert rejected["native_ars_inputs_verified"] == 0
    assert rejected["symbols"][0]["reason"] == "FCI_NATIVE_IDENTITY_OR_READ_AMBIGUOUS"


def test_active_session_defers_postclose_learning_and_still_publishes_native_retrospectives(native):
    _, store = native
    with store.connect() as db:
        db.execute("UPDATE observer_state SET session_state='OPEN'")
    result = release.refresh()
    assert result["result"] == "REFRESHED" and result["state"] == "PARTIAL_SCOPE" and result["exit_code"] == 0
    assert result["counterfactual"]["state"] == "DEFERRED_NOT_DUE"
    assert result["monthly"]["state"] == "DEFERRED_ACTIVE_SESSION"
    assert result["paper_retrospective"]["state"] == "COMPLETE" and result["scalping"]["state"] in {"OBSERVED", "PARTIAL"}
    assert result["paper_retrospective"]["coverage"]["all_retained_rows_read"] is True


@pytest.mark.parametrize("elapsed,budget", [(0, (45, 10)), (96, (45, 4)), (100, (45, 0)),
                                            (105, (40, 0)), (141, None)])
def test_release_limits_scalping_publication_by_parent_slack(native, monkeypatch, elapsed, budget):
    from types import SimpleNamespace
    import rc6_scalping_retrospective as scalping

    calls = []
    materialize = scalping.materialize_until_complete
    clock = SimpleNamespace(seconds=0)
    import rc6_counterfactual_close as close
    shared_clock = SimpleNamespace(monotonic=lambda: clock.seconds)
    monkeypatch.setattr(release, "time", shared_clock)
    monkeypatch.setattr(close, "time", shared_clock)
    fci = release._fci_metadata

    def timed_fci(store, now):
        clock.seconds = elapsed
        return fci(store, now)

    def observe(**kwargs):
        calls.append((kwargs["budget_seconds"], kwargs["publication_reserve_seconds"]))
        return materialize(**kwargs)

    monkeypatch.setattr(release, "_fci_metadata", timed_fci)
    monkeypatch.setattr(scalping, "materialize_until_complete", observe)
    receipt = release.refresh()
    assert receipt["real_orders_sent"] == 0
    if budget is None:
        assert calls == [] and receipt["exit_code"] == 2
        assert receipt["scalping"] == {"state": "BLOCKED", "reason": "SCALPING_RETROSPECTIVE_TIME_BUDGET"}
    else:
        assert calls == [budget] and receipt["exit_code"] == 0


@pytest.mark.parametrize("at,reason,canonical_due", [
    (datetime(2026, 12, 26, 21, 23, tzinfo=timezone.utc), "NON_TRADING_DAY", False),
    (datetime(2026, 12, 24, 21, 23, tzinfo=timezone.utc), "NON_TRADING_DAY", False),
    (datetime(2026, 12, 28, 16, 0, tzinfo=timezone.utc), "PPT_STILL_OPEN_OR_TOO_LATE", False),
    (datetime(2026, 12, 28, 21, 23, tzinfo=timezone.utc), "VERIFIED_PPT_CLOSE", True),
])
def test_release_never_runs_counterfactual_even_when_daily_owner_due(native, monkeypatch, at, reason, canonical_due):
    import rc6_counterfactual_close as close
    from scripts.porota_rootless_jobs import learning_release_receipt_valid
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at
    monkeypatch.setattr(release, "datetime", Clock)
    monkeypatch.setattr(close, "materialize", lambda **kw: pytest.fail("deploy is not canonical CF owner"))
    monkeypatch.setattr(close, "_run", lambda *a, **kw: pytest.fail("deploy performed CF analysis"))
    receipt = release.refresh()
    assert receipt["counterfactual"]["state"] == "DEFERRED_NOT_DUE"
    assert receipt["counterfactual"]["calendar_phase_reason"] == reason
    assert receipt["counterfactual"]["calendar_phase_due"] is canonical_due
    assert receipt["state"] == "PARTIAL_SCOPE" and receipt["real_orders_sent"] == 0
    assert learning_release_receipt_valid(receipt, "c" * 40)
    # The shared artifact retains its historical filename; a release is
    # never authorized to initialize even empty CF schema objects.
    import sqlite3
    artifact = close._reports(native[0], None) / close.DB_NAME
    with sqlite3.connect(artifact) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"monthly_performance", "scalping_audit_runs"} <= tables
        assert not {"closures", "attempts", "scheduled_daily_receipts", "profile_result_cuts",
                    "profile_result_rows", "comparisons", "evidence"} & tables


def test_counterfactual_legacy_budget_failure_summary_remains_allowlisted():
    from rc6_counterfactual_close import COUNTERFACTUAL_FAILURE_PHASES
    from scripts.porota_rootless_jobs import _learning_component_summary, LEARNING_COUNTERFACTUAL_FAILURE_PHASES
    summarized = _learning_component_summary("counterfactual", {
        "state": "BLOCKED", "reason": "DECISION_SESSION_READ_BUDGET",
        "failure_phase": "SOURCE_MANIFEST_HASHES"})
    assert summarized["reason"] == "DECISION_SESSION_READ_BUDGET"
    assert summarized["failure_phase"] == "SOURCE_MANIFEST_HASHES"
    assert LEARNING_COUNTERFACTUAL_FAILURE_PHASES == COUNTERFACTUAL_FAILURE_PHASES
    unknown = _learning_component_summary("counterfactual", {"failure_phase": "/private/path"})
    assert unknown["failure_phase"] is None
