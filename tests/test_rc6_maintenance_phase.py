"""Synchronous ancillary work cannot steal the PAPER scanner's live window."""

from datetime import datetime

import pytest

import bf_production_paper_observer as scanner
import bi_operational_services as services
from be_paper_engine import PaperStore
from de_scheduler_catalog_hf6 import INTERNAL_JOBS


@pytest.fixture
def maintenance(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    calls = []
    # Freeze outside the routine end-of-day report window. Test only real TTL
    # receipts for the ancillary jobs; no network, backup, or broker calls.
    class Clock(datetime):
        # A known weekend has no report window; phase assertions also use a
        # normal trading day before preopen below.
        point = datetime(2026, 12, 20, 18, 30, tzinfo=services.TZ)
        @classmethod
        def now(cls, tz=None):
            return cls.point
    monkeypatch.setattr(services, "datetime", Clock)
    monkeypatch.setenv("PAPER_NEWS_INGEST_ENABLED", "false")
    monkeypatch.setattr(services, "backups_suspended", lambda: False)
    monkeypatch.setattr(services, "collect_sre", lambda *_: calls.append("SRE"))
    monkeypatch.setattr(services, "create_backup", lambda *_, **__: calls.append("DAILY_BACKUP"))
    monkeypatch.setattr(services, "create_history_backup",
                        lambda *_, **__: calls.append("HISTORY_BACKUP"))
    monkeypatch.setattr(services, "refresh_financial", lambda *_: calls.append("FINANCIAL_REFRESH"))
    return store, calls, Clock


@pytest.mark.parametrize("phase", ["OPEN", "PREOPEN", "UNKNOWN"])
@pytest.mark.parametrize("force", [False, True])
def test_due_heavy_maintenance_waits_for_closed(maintenance, phase, force):
    store, calls, _ = maintenance
    services.service_tick(store, phase, force=force)
    # SRE heartbeat continues, and deferred jobs have not acquired a fake run.
    assert calls == ["SRE"]
    with store.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM operational_jobs WHERE job_key IN "
            "('DAILY_BACKUP','HISTORY_BACKUP','FINANCIAL_REFRESH')"
        ).fetchall()
    services.service_tick(store, "CLOSED")
    assert calls == ["SRE", "SRE", "DAILY_BACKUP", "HISTORY_BACKUP", "FINANCIAL_REFRESH"]


def test_backup_suspension_survives_closed_force(maintenance, monkeypatch):
    store, calls, _ = maintenance
    monkeypatch.setattr(services, "backups_suspended", lambda: True)
    services.service_tick(store, "CLOSED", force=True)
    assert calls == ["SRE", "FINANCIAL_REFRESH"]


def test_closed_preserves_failing_job_receipt(maintenance, monkeypatch):
    store, calls, _ = maintenance
    monkeypatch.setattr(services, "backups_suspended", lambda: True)

    def fail(*_):
        raise ValueError("FINANCIAL_REFRESH_FAILED")

    monkeypatch.setattr(services, "refresh_financial", fail)
    services.service_tick(store, "OPEN")
    assert calls == ["SRE"]
    with pytest.raises(ValueError, match="FINANCIAL_REFRESH_FAILED"):
        services.service_tick(store, "CLOSED")
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM operational_jobs WHERE job_key='FINANCIAL_REFRESH'").fetchall()


@pytest.mark.parametrize("phase", ["OPEN", "PREOPEN", "UNKNOWN"])
def test_plain_public_probe_never_due_in_operating_window(phase):
    assert scanner._plain_public_probe_due(phase, 1, 1 + scanner.PUBLIC_CHECK_SECONDS) is False


def test_morning_closed_defers_heavy_maintenance_until_evening(maintenance):
    store, calls, clock = maintenance
    saved = clock.point
    clock.point = datetime(2026, 12, 21, 10, 10, tzinfo=services.TZ)
    services.service_tick(store, "CLOSED", force=True)
    assert calls == ["SRE"]
    clock.point = saved
    services.service_tick(store, "CLOSED")
    assert calls == ["SRE", "SRE", "DAILY_BACKUP", "HISTORY_BACKUP", "FINANCIAL_REFRESH"]


def test_plain_public_probe_closed_keeps_actual_ttl_and_postclose_window():
    evening = datetime(2026, 12, 21, 18, 15, tzinfo=services.TZ).timestamp()
    morning = datetime(2026, 12, 21, 10, 10, tzinfo=services.TZ).timestamp()
    assert not scanner._plain_public_probe_due("CLOSED", evening - scanner.PUBLIC_CHECK_SECONDS + 1, evening)
    assert scanner._plain_public_probe_due("CLOSED", evening - scanner.PUBLIC_CHECK_SECONDS, evening)
    assert not scanner._plain_public_probe_due("CLOSED", morning - scanner.PUBLIC_CHECK_SECONDS, morning)


def test_scheduler_catalog_explains_phase_gate_and_suspension():
    jobs = {job.key: job for job in INTERNAL_JOBS}
    assert "Sólo CLOSED" in jobs["FINANCIAL_REFRESH"].condition
    for key in ("DAILY_BACKUP", "HISTORY_BACKUP"):
        assert "Sólo CLOSED" in jobs[key].condition and "política de backups" in jobs[key].condition


@pytest.mark.parametrize("yy,mm,dd,hh,minute,allowed", [
    (2026, 10, 27, 17, 14, False), (2026, 10, 27, 17, 15, True),
    (2026, 12, 21, 17, 59, False), (2026, 12, 21, 18, 14, False),
    (2026, 12, 21, 18, 15, True), (2026, 12, 25, 18, 15, True),
    (2027, 1, 4, 19, 0, False),
])
def test_postclose_gate_preserves_native_source_window_and_calendar(yy, mm, dd, hh, minute, allowed):
    at = datetime(yy, mm, dd, hh, minute, tzinfo=services.TZ)
    assert services.postclose_maintenance_start("CLOSED", at) is allowed
    assert services.postclose_maintenance_start("OPEN", at) is False


def test_unknown_postclose_source_floor_does_not_authorize_maintenance(monkeypatch):
    import co_market_sessions_hf6 as sessions
    monkeypatch.setattr(sessions, "byma_eod_publication_floor",
                        lambda *_: (_ for _ in ()).throw(ValueError("UNKNOWN_SOURCE_CLOCK")))
    assert not services.postclose_maintenance_start("CLOSED", datetime(2026, 12, 21, 19, tzinfo=services.TZ))


def test_sre_counts_deferred_even_for_forced_open_and_recovered_after_floor(maintenance, monkeypatch):
    store, _, clock = maintenance
    modes=[]
    monkeypatch.setattr(services, "ensure_reports", lambda *_, **__: None)
    monkeypatch.setattr(services, "send_closing_summary", lambda *_: None)
    monkeypatch.setattr(services, "collect_sre", lambda store, include_counts, ready:
                        modes.append((include_counts,ready)))
    monkeypatch.setattr(services, "backups_suspended", lambda: True)
    for phase in ("PREOPEN","OPEN","UNKNOWN"):
        services.service_tick(store, phase, True)
    clock.point=datetime(2026,12,21,17,10,tzinfo=services.TZ)
    # Before late source floor even if PAPER spot is already CLOSED.
    services.service_tick(store,"CLOSED", True)
    assert modes == [(False,True)]*4
    clock.point=datetime(2026,12,21,18,30,tzinfo=services.TZ)
    services.service_tick(store,"CLOSED", True)
    assert modes[-1] == (True,True)
