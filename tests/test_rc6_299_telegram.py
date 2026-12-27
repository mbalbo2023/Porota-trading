"""No sender. Incidents and their evidence go through the real SQLite outbox."""
from datetime import datetime, timedelta

import pytest

import bf_production_paper_observer as scanner
import rc6_operational_alerts as alerts
import rc6_paper_admission_gate as gate

NOW = datetime.fromisoformat("2026-12-15T10:36:18-03:00")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    db = scanner.PaperStore(str(tmp_path / "paper.db"))
    scanner._support_schema(db)
    return db


def messages(store):
    with store.connect() as c:
        return c.execute("SELECT kind,body,state FROM paper_notification_outbox ORDER BY id").fetchall()


def open_notice(store, monkeypatch, *, allowed=False):
    at = NOW.replace(minute=30)
    monkeypatch.setattr(scanner, 'now_iso', lambda: at.isoformat())
    monkeypatch.setattr(gate, 'paper_admission_check', lambda **kw:
                        gate.PaperAdmissionCheck(allowed,"PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID"))
    scanner._announce_phase(store, "PREOPEN", "OPEN")


def test_revalidated_session_resolves_original_hold_once_even_after_restart(store, monkeypatch):
    open_notice(store, monkeypatch)
    assert "HOLD" in messages(store)[0]["body"]
    assert not alerts.report_admission_recovery(store, NOW)
    proof = gate.PaperAdmissionCheck(True, "PAPER_INTRADAY_PREOPEN_RECOVERED", gate.RECOVERY_PHASE,
                                     NOW - timedelta(seconds=1))
    monkeypatch.setattr(gate, "paper_admission_check", lambda **kw: proof)
    for _ in range(2):
        assert alerts.report_admission_recovery(store, NOW)
        scanner._support_schema(store)
    items = messages(store)
    assert [x["kind"] for x in items] == ["SESSION_PHASE","PAPER_ADMISSION_CHANGE"]
    assert "GO" in items[1]["body"] and "10:36:17 ART" in items[1]["body"]
    assert "PAPER_INTRADAY_PREOPEN_RECOVERED" in items[1]["body"]
    assert all(row["state"]=="PENDING" for row in items)


@pytest.mark.parametrize('missing', ('hold','already_go','before','later','stale','paused','wrong_phase','outside','failed'))
def test_no_notice_without_live_evidence_and_a_matching_open_hold(store, monkeypatch, missing):
    if missing != "hold":
        open_notice(store, monkeypatch, allowed=missing=="already_go")
    if missing == "failed":
        with store.connect() as db:
            db.execute("UPDATE paper_notification_outbox SET state='DEAD'")
    original = messages(store)
    dt = dict(before=-400, later=2, stale=-86400).get(missing,-1)
    proof = gate.PaperAdmissionCheck(missing != 'paused', "PAPER_INTRADAY_PREOPEN_RECOVERED",
        "T_MINUS_10" if missing == 'wrong_phase' else gate.RECOVERY_PHASE, NOW+timedelta(seconds=dt))
    monkeypatch.setattr(gate, "paper_admission_check", lambda **kw: proof)
    alerts.report_admission_recovery(store, NOW.replace(hour=17) if missing=='outside' else NOW)
    assert messages(store) == original


def report(store, monkeypatch, sec, state, reason, *, auth=False):
    t=(NOW+timedelta(seconds=sec)).isoformat()
    monkeypatch.setattr(scanner, "now_iso", lambda:t)
    scanner._health(store, alerts.IOL_AUTH if auth else alerts.IOL_MARKET, state,
                    "private: secret", "IOL REST", success=state=="VERDE", evidence=reason)


def test_only_first_isolated_local_miss_is_advisory_with_live_evidence(store, monkeypatch):
    report(store,monkeypatch,0,'VERDE',None)
    report(store,monkeypatch,5,'ROJO','IOL_HTTP_404_ASSET')
    with store.connect() as db:
        state,checked,previous = db.execute("SELECT state,checked_at,last_success_at FROM api_health WHERE component=?",(alerts.IOL_MARKET,)).fetchone()
    assert state=="AMARILLO" and checked!=previous and not messages(store)
    report(store,monkeypatch,30,'ROJO','IOL_LAST_TRADE_STALE')
    assert len(messages(store))==1
    assert "último negocio" in messages(store)[0]["body"]


@pytest.mark.parametrize("reason,phrase",[
    ("IOL_HTTP_401","HTTP 401"), ("IOL_HTTP_429","HTTP 429"),
    ("IOL_TRADE_STREAM_NOT_READY","flujo"), ("IOL_GATEWAY_UNAVAILABLE","Gateway"),
    ("IOL_HTTP_404_ASSET","HTTP 404"), ("IOL_LAST_TRADE_STALE","último negocio"),
    ("untrusted_private","cotizaciones")])
def test_notices_do_not_disclose_details_and_recovery_requires_two_pairs(store, monkeypatch, reason, phrase):
    report(store,monkeypatch,0,'ROJO',reason,auth=reason=='IOL_HTTP_401')
    for i in (1,3):
        report(store,monkeypatch,i,'VERDE',None,auth=True)
        report(store,monkeypatch,i+1,'VERDE',None)
    rows=messages(store)
    assert [x["kind"] for x in rows]==["OPERATIONAL_HEALTH_RED","OPERATIONAL_HEALTH_RECOVERY"]
    assert phrase in rows[0]["body"] and '10:36:18 ART' in rows[0]["body"]
    assert "10:36:22 ART" in rows[1]["body"]
    assert all('private' not in x["body"] and 'secret' not in x["body"] for x in rows)


@pytest.mark.parametrize('why',('IOL_TRADE_STREAM_NOT_READY','IOL_HTTP_429','IOL_HTTP_401',None))
def test_no_relaxation_for_transport_or_unknown_causes(store, monkeypatch, why):
    report(store,monkeypatch,0,'VERDE',None)
    report(store,monkeypatch,5,'ROJO',why)
    assert messages(store)[0]["kind"]=="OPERATIONAL_HEALTH_RED"


@pytest.mark.parametrize("reasons, expected", [
    ([], None),
    (["IOL_LAST_TRADE_STALE"], "IOL_LAST_TRADE_STALE"),
    (["IOL_LAST_TRADE_STALE", "IOL_LAST_TRADE_STALE"], None),
    (["IOL_ASSET_DOLLAR_VENUE_UNVERIFIED", "IOL_TRADE_STREAM_NOT_READY"], "IOL_TRADE_STREAM_NOT_READY"),
    (["IOL_TRADE_STREAM_NOT_READY", "IOL_HTTP_401"], "IOL_HTTP_401"),
    (["provider secret"], None),
])
def test_dispatched_sample_only_and_mixed_failures(reasons, expected):
    outcomes = [dict(read_started=True, reason=code) for code in reasons]
    outcomes.append(dict(read_started=False, reason="IOL_HTTP_429"))
    assert alerts.sample_cause(outcomes) == expected


@pytest.mark.parametrize("start, end, same, reason, comparable, limited", [
    (0, 1, True, None, True, True),
    (0, 1, False, None, False, False),
    (1, 0, True, None, False, False),
    (0, 0, True, None, True, False),
    (True, 2, True, None, False, False),
    (None, None, False, "IOL_HTTP_429", False, True),
])
def test_limit_diagnosis_uses_counters_not_message_copy(start, end, same, reason, comparable, limited):
    before = dict(session_generation="a"*64, rate_limited_attempts=start)
    after = dict(session_generation=("a" if same else "b")*64, rate_limited_attempts=end)
    assert scanner._iol_rate_evidence(before, after, reason) == (comparable, limited)
    assert alerts.sample_cause([], limited=limited) == ("IOL_HTTP_429" if limited else None)
