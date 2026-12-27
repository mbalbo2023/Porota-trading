"""Real SQLite writes only. No Telegram sender or upstream requests."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as scanner
import rc6_operational_alerts as alerts
from tests.test_rc6_iol_operational_alerts import (
    AUTH, MARKET, RECOVERY, RED, START, notices, observe, pair, store,
)


def report(store, monkeypatch, sec, component, state, code=None):
    at = (START + timedelta(seconds=sec)).isoformat()
    monkeypatch.setattr(scanner, "now_iso", lambda: at)
    return scanner._health(store, component, state, "private-detail", "IOL REST",
                           success=state == "VERDE", evidence=code)


def kinds(store):
    return [row["kind"] for row in notices(store)]


@pytest.mark.parametrize("shared", [False, True], ids=["busy", "locked"])
def test_deferred_auth_red_survives_amber_market_without_replaying_health(store, monkeypatch, capsys, shared):
    # Shared cache gives a real SQLITE_LOCKED_SHAREDCACHE. Independent WAL
    # connections exercise SQLITE_BUSY with the production wait budget.
    if shared:
        uri = "file:continuity?mode=memory&cache=shared"

        def connect():
            db = sqlite3.connect(uri, uri=True)
            db.row_factory = sqlite3.Row
            return db

        anchor = connect()
        with closing(store.connect()) as source:
            source.backup(anchor)
        store = SimpleNamespace(connect=connect)
    pair(store, monkeypatch, 0)
    with closing(store.connect()) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert not report(store, monkeypatch, 10, AUTH, "ROJO", "IOL_HTTP_401")
        assert not report(store, monkeypatch, 11, AUTH, "ROJO", "IOL_GATEWAY_UNAVAILABLE")
        blocker.rollback()
    logs = capsys.readouterr().err
    assert "private-detail" not in logs
    for line in logs.splitlines():
        item = json.loads(line)
        assert item["sqlite_errorcode"] & 255 == (sqlite3.SQLITE_LOCKED if shared else sqlite3.SQLITE_BUSY)
        assert item["red_pending"] and item["state"] == "ROJO"
    assert not kinds(store)
    state, _ = scanner._iol_market_health({}, {}, requested=1, samples=[], at=scanner.now_iso(),
                                          broker=None, interruption="IOL_HTTP_401")
    assert state == "AMARILLO"
    assert report(store, monkeypatch, 12, MARKET, state)
    (red,) = notices(store)
    assert red["kind"] == RED and "HTTP 401" in red["body"] and "private-detail" not in red["body"]
    assert datetime.fromisoformat(red["created_at"]) == START + timedelta(seconds=10)
    with closing(store.connect()) as db:
        row = db.execute("SELECT state,checked_at FROM api_health WHERE component=?", (AUTH,)).fetchone()
        assert tuple(row) == ("VERDE", START.isoformat())
    pair(store, monkeypatch, 15)
    assert kinds(store) == [RED]
    pair(store, monkeypatch, 20)
    assert kinds(store) == [RED, RECOVERY]
    assert notices(store)[-1]["event_key"] == red["event_key"].replace(":BAD:", ":GOOD:")
    if shared:
        anchor.close()


@pytest.mark.parametrize("lost", ["VERDE", "ROJO"])
def test_full_cycle_lost_after_first_pair_breaks_recovery_even_inside_fresh_window(store, monkeypatch, lost):
    observe(store, monkeypatch, AUTH, "ROJO", 0)
    pair(store, monkeypatch, 5)
    with closing(store.connect()) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert not report(store, monkeypatch, 10, AUTH, lost)
        assert not report(store, monkeypatch, 11, MARKET, "VERDE" if lost == "VERDE" else "AMARILLO")
    pair(store, monkeypatch, 15)
    assert kinds(store) == [RED]
    pair(store, monkeypatch, 20)
    assert kinds(store) == [RED, RECOVERY]


def test_repeating_last_commit_does_not_bridge_an_unobserved_cycle(store, monkeypatch):
    observe(store, monkeypatch, AUTH, "ROJO", 0)
    pair(store, monkeypatch, 5)
    with closing(store.connect()) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert not report(store, monkeypatch, 10, AUTH, "VERDE")
        assert not report(store, monkeypatch, 11, MARKET, "VERDE")
    pair(store, monkeypatch, 5)
    pair(store, monkeypatch, 15)
    assert kinds(store) == [RED]
    pair(store, monkeypatch, 20)
    assert kinds(store) == [RED, RECOVERY]


def test_pending_market_red_is_sanitized_and_retired_only_on_successful_enqueue(store, monkeypatch, capsys):
    with closing(store.connect()) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert not report(store, monkeypatch, 5, MARKET, "ROJO", "private-code")
    assert "private" not in repr(store._iol_alert_continuity)
    assert "private" not in capsys.readouterr().err

    def fail(*args, **kwargs):
        raise RuntimeError("outbox unavailable")

    with monkeypatch.context() as isolated:
        isolated.setattr(alerts, "enqueue", fail)
        observe(store, isolated, AUTH, "VERDE", 10)
    assert not notices(store)
    pair(store, monkeypatch, 12)
    (red,) = notices(store)
    assert red["kind"] == RED and MARKET in red["body"] and "private" not in red["body"]
    assert datetime.fromisoformat(red["created_at"]) == START + timedelta(seconds=5)
    pair(store, monkeypatch, 15)
    assert kinds(store) == [RED, RECOVERY]


def test_deferred_single_advisory_cannot_hide_a_second_miss(store, monkeypatch):
    pair(store, monkeypatch, 0)
    with closing(store.connect()) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert not report(store, monkeypatch, 2, MARKET, "ROJO", "IOL_HTTP_404_ASSET")
    observe(store, monkeypatch, AUTH, "VERDE", 3)
    assert not kinds(store)
    assert report(store, monkeypatch, 4, MARKET, "ROJO", "IOL_HTTP_404_ASSET")
    assert kinds(store) == [RED]


@pytest.mark.parametrize("boundary", ["pid", "build", "tree", "store", "session", "closed"])
def test_pending_red_is_local_to_scanner_and_open_session(store, monkeypatch, boundary):
    with closing(store.connect()) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        assert not report(store, monkeypatch, 5, AUTH, "ROJO", "IOL_HTTP_401")
    at = 10
    if boundary == "pid":
        pid = alerts.os.getpid()
        monkeypatch.setattr(alerts.os, "getpid", lambda: pid + 1)
    elif boundary in ("build", "tree"):
        variable = "POROTA_BUILD_SHA" if boundary == "build" else "POROTA_CANDIDATE_TREE_SHA"
        monkeypatch.setenv(variable, "b" * 40)
    elif boundary == "store":
        store = scanner.PaperStore(store.path)
    elif boundary == "session":
        at += 3 * 86400  # Friday to Monday
    else:
        at += 6 * 3600
    pair(store, monkeypatch, at)
    assert not kinds(store)


def test_previous_scanner_cannot_supply_the_first_recovery_pair(store, monkeypatch):
    observe(store, monkeypatch, AUTH, "ROJO", 0)
    pair(store, monkeypatch, 5)
    store = scanner.PaperStore(store.path)
    pair(store, monkeypatch, 10)
    assert kinds(store) == [RED]
    pair(store, monkeypatch, 15)
    assert kinds(store) == [RED, RECOVERY]


def cut(attempts, *, authenticated, rejection=None):
    results = {"scanner/quote/200": 4}
    if rejection:
        results[rejection] = 1
    return dict(provider="IOL_REST", session_generation="a"*64, authenticated=authenticated,
                wire_attempts=attempts, wire_usage=dict(
                    http_results=results, attempts_last_minute=sum(results.values())))


@pytest.mark.parametrize("route", ["exit_reader/depth/401", "exit_reader/asset/401"])
def test_explicit_new_exit_rejection_describes_unverified_auth_without_downgrading(store, monkeypatch, route):
    pair(store, monkeypatch, 0)
    code = alerts.auth_failure_cause(None, cut(10, authenticated=True),
                                     cut(12, authenticated=False, rejection=route))
    assert code == "IOL_AUTH_EXIT_401"
    assert report(store, monkeypatch, 3, AUTH, "ROJO", code)
    (red,) = notices(store)
    assert red["kind"] == RED
    with closing(store.connect()) as db:
        state, detail = db.execute("SELECT state,detail FROM api_health WHERE component=?", (AUTH,)).fetchone()
    assert state == "ROJO"
    for message in (red["body"], detail):
        assert "HTTP 401" in message and "lector de salidas" in message
        assert "exit_reader/" not in message and "a"*64 not in message


@pytest.mark.parametrize("case", [
    "old", "other", "wrong_endpoint", "wrong_owner", "no_growth", "bad_count", "missing", "invalid",
    "authenticated", "other_provider", "direct", "gateway",
])
def test_no_exit_attribution_by_proximity_or_invalid_results(case):
    route = "exit_reader/depth/401"
    before = cut(10, authenticated=True, rejection=route if case == "old" else None)
    rejection = {"other": "scanner/asset/401", "wrong_endpoint": "exit_reader/private/401"}.get(case, route)
    after = cut(12, authenticated=case == "authenticated", rejection=rejection)
    if case == "wrong_owner":
        after["session_generation"] = "b"*64
    elif case == "no_growth":
        after["wire_attempts"] = 10
    elif case == "bad_count":
        after["wire_usage"]["http_results"][route] = True
    elif case == "missing":
        before.pop("wire_usage")
    elif case == "invalid":
        after["wire_usage"]["attempts_last_minute"] = 11
    elif case == "other_provider":
        before["provider"] = "unknown"
    elif case == "direct":
        assert alerts.auth_failure_cause("IOL_HTTP_401", before, after) == "IOL_HTTP_401"
        return
    elif case == "gateway":
        assert alerts.auth_failure_cause(None, before, None) == "IOL_GATEWAY_METRICS_UNVERIFIED"
        return
    assert alerts.auth_failure_cause(None, before, after) is None


@pytest.mark.parametrize("venues", [0, 1, 2])
def test_unmatched_trade_and_unverified_venue_remain_red(store, monkeypatch, venues):
    pair(store, monkeypatch, 0)
    reasons = ["IOL_TRADE_QUOTE_MISMATCH"] + ["IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"] * venues
    outcomes = [dict(read_started=True, reason=r) for r in reasons]
    outcomes.append(dict(read_started=False, reason="IOL_SERVICE_WINDOW_DEFERRED"))
    code = alerts.market_sample_cause(outcomes, {}, {}, counted=False, limited=False,
                                      measured_at=START, checked_at=START)
    assert report(store, monkeypatch, 5, MARKET, "ROJO", code)
    (red,) = notices(store)
    assert red["kind"] == RED and "conciliar" in red["body"]
    assert ("plaza en dólares" in red["body"]) == bool(venues)
    outcomes.append(dict(read_started=True, reason="private"))
    assert alerts.sample_cause(outcomes) is None
    outcomes.append(dict(read_started=True, reason="IOL_HTTP_401"))
    assert alerts.sample_cause(outcomes) == "IOL_HTTP_401"
