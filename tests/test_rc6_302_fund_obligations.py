"""Health timeout, independent exact NAV reads and multi-day holdings."""
from contextlib import nullcontext
from datetime import timedelta
from unittest.mock import Mock

import pytest

import rc6_iol_family_reference as reference
from scripts import porota_rootless_jobs as jobs
from scripts import rc6_iol_observation_collect as collector
from tests.test_rc6_302_fci_eod import ATTEMPT, pending
from tests.test_porota_rootless_jobs import frozen_scheduler_time
from tests.test_rc6_iol_migration_offhost import _scheduled_reference_clients, iol_gateway
from tests.test_rc6_iol_native_fund_history import bar, setup_collector
from tests.test_rc6_paper_retrospective import _fund_history, native

NOW = ATTEMPT + timedelta(hours=1, minutes=2)


@pytest.mark.parametrize(("reason", "http", "probe", "eligible"), [
    ("IOL_GATEWAY_READ_DEADLINE", None, False, True),
    ("IOL_GATEWAY_READ_DEADLINE", None, True, False),
    ("IOL_GATEWAY_READ_DEADLINE", 429, False, False),
    ("IOL_REST_AUTH_ON_HOLD", 401, False, False),
    ("IOL_GATEWAY_HEALTH_TIMEOUT", None, False, False),
])
def test_health_stays_failed_and_never_repeats_its_rpc(monkeypatch, tmp_path, reason, http, probe, eligible):
    current = dict(source_sha="a"*40, image_id="b"*64, database={"id": "test"}, market_provider="IOL_REST")
    monkeypatch.setattr(jobs, "scheduler_lock", lambda *_: nullcontext())
    monkeypatch.setattr(jobs, "verified_host", lambda *_: (None, current, {}))
    monkeypatch.setattr(jobs, "database_snapshot", lambda *_: current["database"])
    monkeypatch.setattr(jobs, "run_paper_revalidation", lambda *a, **kw: None)
    check = Mock(return_value=dict(source="IOL_REST", result=reason, http_status=http, exit_code=2))
    refresh = Mock(return_value={"state": "DEFERRED", "reason": "IOL_REST_AUTH_ON_HOLD"})
    monkeypatch.setattr(jobs, "run_iol_job", check)
    monkeypatch.setattr(jobs, "refresh_pending_fund_nav", refresh)
    # This fixture isolates retry/NAV obligations, not the independent public
    # reference-renewal window exercised in DispatcherTests.
    with frozen_scheduler_time("2026-12-28T14:10:00+00:00"):
        result = jobs.run_job(jobs.IOL_HEALTH, root=tmp_path, identity=object(), verify_rest=probe)
    assert result["commands"] == [check.return_value] and result["exit_code"] == 2
    assert check.call_count == 1 and refresh.call_count == int(eligible)
    assert ("fci_pending_nav" in result) == eligible


@pytest.mark.parametrize("active", ["no_session", "valid", "expires"])
def test_pending_job_checks_owner_and_never_grants_oauth(tmp_path, iol_gateway, monkeypatch, capsys, active):
    symbol = "ADRDOLA"
    path = tmp_path / "paper.db"
    pending(path, symbol)
    wire, args, _ = setup_collector(iol_gateway, tmp_path, symbol, path)
    wire.now = NOW
    wire.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(ATTEMPT, "11.30")]}
    client, health = _scheduled_reference_clients(*iol_gateway[:2])
    if active != "no_session":
        assert health.call("authenticate", {}) == {"result": "AUTHENTICATED"}
    if active == "expires":
        status = client.owner_status
        def expire_after_pin():
            result = status()
            assert result["authenticated"] is True
            wire.now += timedelta(minutes=20)
            return result
        monkeypatch.setattr(client, "owner_status", expire_after_pin)
    before = list(wire.calls)
    def create(db, *, consumer, allow_renew):
        assert consumer == "collector" and allow_renew is False
        client.allow_renew = allow_renew
        return client
    monkeypatch.setattr(collector, "IOLGatewayReferenceClient", create)
    monkeypatch.setattr(collector, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setattr(collector, "DEFAULT_DB", str(path))
    assert collector.collect_funds(NOW, max_steps=8, pending_only=True) == 0
    result = jobs.fund_collection_receipt(capsys.readouterr().out)
    assert result["oauth_calls"] == 0
    if active == "valid":
        assert result["state"] == "UPDATED" and result["observed"] == 1
        assert wire.calls == before + [symbol, "bars"]
    else:
        assert result["state"] == "DEFERRED" and result["reason"] == "IOL_REST_AUTH_ON_HOLD"
        assert result["remaining"] == 1 and wire.calls == before


@pytest.mark.parametrize("state", ["SETTLED", "NAV_MARKED"])
def test_holdings_stage_completed_sessions_after_cash_requests_before_discovery(native, tmp_path, iol_gateway, state):
    path, store = native
    symbol = "IOLCAMA"
    with store.connect() as db:
        _fund_history(db, symbol, redeemed=False)
        db.execute("UPDATE paper_family_lifecycle SET state=?", (state,))
    def plan(at):
        return reference.fund_daily_read_due(root=tmp_path, db_path=str(path), now=at)
    wire, args, tick = setup_collector(iol_gateway, tmp_path, symbol, path)
    before = NOW.replace(hour=18, minute=14, second=59)
    assert plan(before)["required_valuation_date"] == "2026-12-14"
    assert plan(NOW)["required_valuation_date"] == "2026-12-15"
    assert plan(NOW)["reason"] == "FCI_PAPER_EXACT_VALUATION_DUE"
    assert reference.cash_reference_priority(root=tmp_path, db_path=str(path), now=NOW)
    wire.responses["bars"] = {**args, "total_bars": 1, "bars": [bar(ATTEMPT, "11.30")]}
    record = tick(NOW, funds_only=True, pending_only=True)
    history = record["fci_nav_histories"][symbol]
    assert history["requested_from"] == history["requested_to"] == "2026-12-15"
    tomorrow = NOW + timedelta(days=1)
    assert not reference.fund_daily_read_due(root=tmp_path, db_path=str(path), now=tomorrow.replace(hour=11),
                                             pending_only=True)["due"]
    assert plan(tomorrow)["required_valuation_date"] == "2026-12-16"
    with store.connect() as db:
        assert tuple(db.execute("SELECT state,ledger_total FROM paper_family_lifecycle").fetchone()) == (state, "-1000")
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    pending(path, "ADRDOLA")
    assert plan(tomorrow)["symbol"] == "ADRDOLA"
    assert plan(tomorrow)["required_valuation_date"] == "2026-12-15"
