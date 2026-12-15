"""Reproduce measured IOL session boundaries using only temporary SQLite."""
from datetime import timedelta

import pytest

import bf_production_paper_observer as scanner
import rc6_operational_alerts as alerts
from rc6_iol_intraday import FRESH_SECONDS
from tests.test_rc6_iol_operational_alerts import (
    AUTH, MARKET, RECOVERY, RED, START, notices, observe, pair, store,
)

NOT_READY = "IOL_TRADE_STREAM_NOT_READY"
VENUE = "IOL_ASSET_DOLLAR_VENUE_UNVERIFIED"


def metrics(generation, age_ms, *, connections=12, subscribed=600, protected=1, grant=None, failure=None):
    results = {"scanner/quote/200": 8, "exit_reader/depth/200": 10}
    if grant:
        results[grant + "/oauth/200"] = 1
    if failure:
        results[failure] = 1
    return dict(
        provider="IOL_REST", session_generation="a" * 64, authenticated=True, wire_budget_attached=True,
        catalog_scope_state="CURRENT", trade_stream_state="SUBSCRIBED", wire_attempts=210 if grant else 200,
        wire_usage=dict(http_results=results, attempts_last_minute=sum(results.values())),
        wire_budget={"cooldown_seconds": 0}, rate_limited_attempts=0, exit_wire_plan={"position_count": 1},
        trade_coverage=dict(
            depth_shadow={"generation": generation, "generation_ms": age_ms}, catalog_transport_keys=8286,
            protected_desired=1, protected_subscribed=protected, continuous_subscribed=protected,
            rotating_subscribed=subscribed-protected, open_connections=connections,
            pool_state="DEGRADED", degradation_reason="IOL_WS_ROTATION_CAPACITY",
        ),
    )


def miss(store, monkeypatch, before, after, reasons, sec=12, lag=1):
    checked = (START + timedelta(seconds=sec)).isoformat()
    measured = (START + timedelta(seconds=sec-lag)).isoformat()
    state, detail = scanner._iol_market_health(
        before, after, requested=len(reasons), samples=[], at=checked, broker=None, interruption=None)
    assert state == "ROJO"
    counted, limited = scanner._iol_rate_evidence(before, after, None)
    evidence = alerts.market_sample_cause(
        [dict(reason=r, read_started=True) for r in reasons], before, after, counted=counted,
        limited=limited, measured_at=measured, checked_at=checked)
    monkeypatch.setattr(scanner, "now_iso", lambda: checked)
    with store.connect() as db:
        prior = db.execute("SELECT last_success_at FROM api_health WHERE component=?", (MARKET,)).fetchone()[0]
    scanner._health(store, MARKET, state, detail, "IOL REST", success=False, evidence=evidence)
    with store.connect() as db:
        state, last, detail = db.execute("SELECT state,last_success_at,detail FROM api_health WHERE component=?",
                                         (MARKET,)).fetchone()
        assert last == prior and db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0
    return state, detail


@pytest.mark.parametrize("generation,age,connections,protected,failures,grant", [
    (5, 5765, 5, 0, 8, "collector"),    # #193 cycle 20181
    (7, 3462, 3, 1, 1, "collector"),    # 20235
    (8, 5813, 6, 1, 1, "scanner"),      # 20262
])
def test_exit_401_and_successful_grant_still_report_a_red_sample(
        store, monkeypatch, generation, age, connections, protected, failures, grant):
    pair(store, monkeypatch, 0)
    before = metrics(generation-1, 897380)
    after = metrics(generation, age, connections=connections, subscribed=50*connections,
                    protected=protected, failure="exit_reader/depth/401", grant=grant)
    state, detail = miss(store, monkeypatch, before, after, [NOT_READY]*failures + [VENUE])
    (notice,) = notices(store)
    assert state == "ROJO" and notice["kind"] == RED
    for message in (notice["body"], detail):
        assert all(s in message for s in ("60 s", "HTTP 401", "lector de salidas", "HTTP 200"))
        assert "exit_reader/" not in message and "oauth/" not in message and "a"*64 not in message


@pytest.mark.parametrize("role", ["scanner", "collector", "health", "exit_reader"])
@pytest.mark.parametrize("code", [401, 403, 429])
def test_other_owner_consumers_cannot_hide_http_failures(store, monkeypatch, role, code):
    pair(store, monkeypatch, 0)
    other = metrics(2, 3200, connections=3, subscribed=150, grant="health", failure=f"{role}/asset/{code}")
    state, _ = miss(store, monkeypatch, metrics(1, 839000), other, [NOT_READY])
    (notice,) = notices(store)
    assert state == "ROJO" and notice["kind"] == RED
    if code == 401:
        assert "HTTP 401" in notice["body"] and "HTTP 200" in notice["body"]
        assert ("lector de salidas" in notice["body"]) == (role == "exit_reader")


@pytest.mark.parametrize("reason,phrase", [("IOL_HTTP_404_ASSET", "HTTP 404"),
                                           ("IOL_LAST_TRADE_STALE", "último negocio")])
@pytest.mark.parametrize("failure", ["missing", "exit_401", "protected"])
def test_red_asset_retains_specific_diagnosis(store, monkeypatch, reason, phrase, failure):
    pair(store, monkeypatch, 0)
    before = metrics(2, 10000)
    after = metrics(2, 15000, protected=0 if failure == "protected" else 1,
                    failure="exit_reader/depth/401" if failure == "exit_401" else None)
    after["wire_attempts"] += 3
    if failure == "missing":
        after.pop("wire_usage")
    state, detail = miss(store, monkeypatch, before, after, [reason])
    assert state == "ROJO" and phrase in detail and phrase in notices(store)[0]["body"]


@pytest.mark.parametrize("route,expected", [
    ("collector/asset/404", "AMARILLO"), ("collector/quote/404", "AMARILLO"),
    ("collector/depth/404", "ROJO"), ("exit_reader/asset/404", "ROJO"),
    ("exit_reader/depth/404", "ROJO"), ("scanner/quote/404", "ROJO"),
])
def test_only_missing_independent_reference_may_coexist_with_reconnection(store, monkeypatch, route, expected):
    pair(store, monkeypatch, 0)
    before = metrics(1, 839000, failure="collector/quote/404")
    after = metrics(2, 5813, connections=6, subscribed=300, grant="scanner", failure=route)
    assert miss(store, monkeypatch, before, after, [NOT_READY])[0] == expected
    assert [r["kind"] for r in notices(store)] == ([] if expected == "AMARILLO" else [RED])


def test_existing_cooldown_does_not_refresh_success_or_count_as_recovery(store, monkeypatch):
    pair(store, monkeypatch, 0)
    observe(store, monkeypatch, MARKET, "ROJO", 2)
    pair(store, monkeypatch, 3)
    before = metrics(1, 839000)
    before["wire_budget"]["cooldown_seconds"] = 5
    after = metrics(2, 3500, connections=3, subscribed=150, grant="scanner")
    state, note = scanner._iol_market_health(
        before, after, requested=1, samples=[], at=(START + timedelta(seconds=6)).isoformat(),
        broker=None, interruption=None)
    assert state == "AMARILLO" and "pausa" in note
    observe(store, monkeypatch, MARKET, state, 6)
    with store.connect() as db:
        last = db.execute("SELECT last_success_at FROM api_health WHERE component=?", (MARKET,)).fetchone()[0]
        assert last == (START + timedelta(seconds=4)).isoformat()
    pair(store, monkeypatch, 8)
    assert [r["kind"] for r in notices(store)] == [RED]
    pair(store, monkeypatch, 10)
    assert [r["kind"] for r in notices(store)] == [RED, RECOVERY]


@pytest.mark.parametrize("case", [
    "g1", "same", "jump", "deadline", "expired", "delayed_write", "owner", "no_ack", "full",
    "auth", "no_exit", "missing_held", "changed_scope", "no_budget", "ws_rejected",
    "no_results", "bad_result", "bad_total", "no_grant", "old_grant", "prior_401", "new_429",
    "unknown_rate", "unknown_reads", "other_failure", "old_success", "bool_age", "bool_ack", "transport",
])
def test_only_a_proven_healthy_change_of_bearer_can_defer_one_notice(store, monkeypatch, case):
    pair(store, monkeypatch, 0)
    before = metrics(1, 839000)
    after = metrics(2, 3500, connections=3, subscribed=150, grant="scanner")
    coverage = after["trade_coverage"]
    depth, wire = coverage["depth_shadow"], after["wire_usage"]
    cases = {
        "g1": (depth, "generation", 1), "same": (before["trade_coverage"]["depth_shadow"], "generation", 2),
        "jump": (depth, "generation", 3), "deadline": (depth, "generation_ms", 14000),
        "expired": (depth, "generation_ms", 14001), "bool_age": (depth, "generation_ms", True),
        "owner": (after, "session_generation", "d"*64), "auth": (after, "authenticated", False),
        "no_exit": (coverage, "protected_subscribed", 0), "missing_held": (after, "exit_wire_plan", {}),
        "changed_scope": (after, "catalog_scope_state", "LAST_VERIFIED"), "no_budget": (after, "wire_budget", {}),
        "ws_rejected": (coverage, "degradation_reason", "IOL_WS_AUTH_REJECTED"),
        "no_results": (wire, "http_results", None), "bad_result": (wire["http_results"], "scanner/oauth/200", True),
        "bad_total": (wire, "attempts_last_minute", 100), "new_429": (after, "rate_limited_attempts", 1),
        "unknown_rate": (after, "rate_limited_attempts", None), "unknown_reads": (before, "wire_attempts", None),
        "bool_ack": (coverage, "rotating_subscribed", True),
    }
    if case in cases:
        target, key, value = cases[case]
        target[key] = value
    if case == "no_ack":
        coverage.update(continuous_subscribed=0, rotating_subscribed=0)
    if case == "full":
        coverage.update(open_connections=12, rotating_subscribed=599)
    if case == "no_grant":
        after.update(wire_usage=before["wire_usage"])
    if case == "old_grant":
        before.update(wire_usage=after["wire_usage"])
    if case == "prior_401":
        before = metrics(1, 839000, failure="collector/asset/401")
    if case == "transport":
        after = metrics(2, 3500, connections=3, subscribed=150, grant="scanner", failure="scanner/quote/TRANSPORT_ERROR")
    reasons = [NOT_READY, "SCANNER_SQLITE_ERROR"] if case == "other_failure" else [NOT_READY]
    state, _ = miss(store, monkeypatch, before, after, reasons, sec=FRESH_SECONDS+2 if case == "old_success" else 20,
                    lag=12 if case == "delayed_write" else 1)
    assert state == ("AMARILLO" if case == "deadline" else "ROJO")
    assert [r["kind"] for r in notices(store)] == ([] if case == "deadline" else [RED])


def test_partial_ack_never_certifies_a_recovery_and_second_miss_is_red(store, monkeypatch):
    pair(store, monkeypatch, 0)
    first = metrics(1, 839000)
    second = metrics(2, 3500, connections=3, subscribed=150, grant="scanner")
    state, detail = miss(store, monkeypatch, first, second, [NOT_READY], sec=5)
    assert state == "AMARILLO" and "sin pares útiles" in detail and not notices(store)
    observe(store, monkeypatch, AUTH, "VERDE", 6)
    assert miss(store, monkeypatch, first, second, [NOT_READY], sec=8)[0] == "ROJO"
    assert [r["kind"] for r in notices(store)] == [RED]
    pair(store, monkeypatch, 9)
    assert [r["kind"] for r in notices(store)] == [RED]
    pair(store, monkeypatch, 12)
    assert [r["kind"] for r in notices(store)] == [RED, RECOVERY]
    assert all(r["state"] == "PENDING" for r in notices(store))
