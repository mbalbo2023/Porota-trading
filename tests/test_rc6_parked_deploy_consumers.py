"""Physical consumers distinguish parked liveness from analytical freshness."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import os
from pathlib import Path

import pytest

from rc6_shadow_runtime.persistence import EvidenceFiles
from scripts import porota_rootless_host as host
from scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE

SHA = "a" * 40
TREE = "b" * 40
NOW = datetime(2026, 12, 26, 19, tzinfo=timezone.utc)
WORKER = {"pid": 42, "pid_alive": True, "state": "RUNNING",
          "started_at": (NOW - timedelta(seconds=120)).isoformat(), "start_ticks": 12345}


def receipt(at=NOW, **overrides):
    return {"schema": "rc6.shadow-parked.v1", "state": "PARKED_NOT_DUE", "reason": "NO_TRADING_SESSION",
            "session_date_ar": "2026-12-26", "observed_at": at.isoformat(), "source_sha": SHA,
            "candidate_tree_sha": TREE, "source_freshness_renewed": False, "provider_requests": 0,
            "real_orders_sent": 0, "real_routes": "NOT_CALLED", "worker_pid": WORKER["pid"],
            "worker_start_ticks": WORKER["start_ticks"], **overrides}


def publish(root, payload):
    with EvidenceFiles(root) as files:
        files.write("postclose-parked.json", payload, payload_limit=16384)


def test_two_fresh_heartbeats_bound_to_exact_running_worker(tmp_path):
    root = tmp_path / "shadow"
    first_at = NOW - timedelta(seconds=30)
    publish(root, receipt(first_at))
    first = host.observe_shadow_parked(root, WORKER, SHA, TREE, at=NOW)
    assert first["state"] == "PARKED_NOT_DUE"
    assert first["learning_validated"] is False
    inputs = dict(root=root, source_sha=SHA, source_tree=TREE, now=NOW, started=NOW - timedelta(minutes=3))
    gate = host.classify_shadow_parked(first, None, **inputs)
    assert gate["status"] == "PENDING"
    assert host.classify_shadow_parked(first, first, **inputs)["status"] == "PENDING"
    publish(root, receipt())
    second = host.observe_shadow_parked(root, WORKER, SHA, TREE, at=NOW)
    checked = host.classify_shadow_parked(second, first, **inputs)
    assert checked["status"] == "READY"
    assert checked["acceptance_mode"] == "PARKED_NOT_DUE"
    assert checked["heartbeat_count"] == 2
    assert checked["learning_validated"] is False
    assert checked["source_freshness_renewed"] is False
    # Different PID/start identity means that the second receipt is the first
    # observation of another worker; no restart can satisfy the two-cut gate.
    for change in ({"worker_pid": 99}, {"worker_start_ticks": 456}):
        publish(root, receipt(**change))
        assert host.classify_shadow_parked({**second, **change}, first, **inputs)["status"] == "PENDING"
    publish(root, receipt())
    for change in ({"source_sha": "f" * 40}, {"real_orders_sent": False},
                   {"provider_requests": 1}, {"learning_validated": True},
                   {"source_freshness_renewed": True},
                   {"observed_at": (NOW + timedelta(seconds=1)).isoformat()}):
        publish(root, receipt(**change))
        assert host.classify_shadow_parked({**second, **change}, first, **inputs)["status"] == "PENDING"
    publish(root, receipt())


@pytest.mark.parametrize("change", [
    {"worker_pid": 99}, {"worker_start_ticks": 54321},
    {"observed_at": (NOW - timedelta(seconds=91)).isoformat()},
    {"observed_at": (NOW + timedelta(seconds=1)).isoformat()},
    {"candidate_tree_sha": "f" * 40}, {"provider_requests": False},
    {"real_orders_sent": 1}, {"source_freshness_renewed": True},
])
def test_invalid_receipt_never_becomes_liveness(tmp_path, change):
    root = tmp_path / "shadow"
    publish(root, receipt(**change))
    assert host.observe_shadow_parked(root, WORKER, SHA, TREE, at=NOW)["state"] == "NO_VERIFICADO"


def test_parked_before_current_worker_start_is_rejected(tmp_path):
    root = tmp_path / "shadow"
    publish(root, receipt(NOW - timedelta(seconds=30)))
    restarted = {**WORKER, "started_at": (NOW - timedelta(seconds=10)).isoformat()}
    assert host.observe_shadow_parked(root, restarted, SHA, TREE, at=NOW)["state"] == "NO_VERIFICADO"
    assert host.observe_shadow_parked(root, {**WORKER, "pid_alive":False}, SHA, TREE, at=NOW)["state"] == "NO_VERIFICADO"


def test_parked_runtime_metrics_never_claim_new_publication(tmp_path):
    namespace = {"__name__": "parked_metrics_test"}
    exec(compile(CONTAINER_PROBE, "<rc6-runtime-probe>", "exec"), namespace)
    class Clock(datetime):
        @classmethod
        def now(cls, _=None):
            return NOW
    namespace["datetime"] = Clock
    namespace["artifact_root"] = lambda _db: tmp_path
    root = tmp_path / "dynamic-shadow"
    publish(root, receipt())
    # The prior generation must not supply today's live status or a P95
    # on Saturday, even when a previous cut exists.
    with EvidenceFiles(root) as files:
        files.write("status.json", {"status": "SHADOW_OBSERVING", "as_of": NOW.isoformat()})
    result = namespace["shadow_metrics"](WORKER, SHA, TREE)
    assert result["state"] == "PARKED_NOT_DUE"
    assert result["parked"]["worker_pid"] == WORKER["pid"]
    assert result["source_freshness_renewed"] is False
    assert result["learning_validated"] is False
    assert result["publication_window"]["state"] == "NOT_DUE"
    assert result["publication_window"]["open_cycle_p95_seconds"] is None
    publish(root, receipt(worker_pid=333))
    assert namespace["shadow_metrics"](WORKER, SHA, TREE)["state"] == "NO_VERIFICADO"


def test_dashboard_parked_uses_heartbeat_not_historical_generation(tmp_path, monkeypatch):
    from rc6_trader_dashboard.projection import Projection
    from rc6_trader_dashboard.components import PAGE_REASONS, badge
    root = tmp_path / "dynamic-shadow"
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    monkeypatch.setenv("POROTA_SHADOW_RUNTIME_ROOT", str(root))
    publish(root, receipt())
    projection = Projection(SimpleNamespace(path=tmp_path/"paper.db", now=NOW))
    assert projection.shadow["state"] == "SHADOW_PARKED_NOT_DUE"
    assert projection.shadow_fresh is False
    worker = projection.shadow_worker()
    assert worker["state"] == "SHADOW_PARKED_NOT_DUE"
    assert worker["source"].startswith("postclose-parked.json")
    assert worker["as_of"] == NOW.isoformat()
    assert worker["freshness"] == "FRESH"  # heartbeat, not analytical data
    assert worker["reason"] == "NO_TRADING_SESSION"
    assert worker["detail"]["aprendizaje_validado"] is False
    assert worker["detail"]["evidencia_mercado_renovada"] is False
    assert "No hay rueda" in PAGE_REASONS["NO_TRADING_SESSION"]
    assert "trabajo no debido" in badge(worker["state"])


@pytest.mark.parametrize("published,prior_unsafe", [(True, False), (False, False), (True, True)])
def test_canonical_postflight_requires_two_current_heartbeats_before_resource_probes(tmp_path, monkeypatch, published, prior_unsafe):
    """Real postflight control flow; mocked container calls, actual receipt reads."""
    manager = host.Host(tmp_path, host.Identity(os.getuid(), os.getgid(), "test", tmp_path))
    elapsed = [0]
    started = NOW - timedelta(seconds=120)
    root = tmp_path / "data/paper_v17/artifacts/observer_v17.db/dynamic-shadow"
    if prior_unsafe:
        with EvidenceFiles(root) as files:
            files.write("status.json", {"status": "FAIL_CLOSED",
                "as_of":"2026-12-23T21:25:00+00:00", "real_orders_sent":1,
                "provider_requests":0, "real_routes":"NOT_CALLED"})
    children = {role: {"state": "RUNNING", "pid": number + 10, "alive": True,
                       "started_at": started.isoformat()}
                for number, role in enumerate(host.controller_roles("IOL_REST", shadow_isolated=True))}
    expected_sale = {"release_sha256": "a" * 64, "policy_sha256": "b" * 64, "variants": None,
                     "model": "VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS"}
    observed_sale = dict(expected_sale, state="ACTIVE_PAPER", signer_key_sha256="c" * 64,
                         signer_pid=children["exit_reader"]["pid"])
    roles = {role: str(index) * 64 for index, role in enumerate(host.runtime_roles({"shadow_isolated": True}), 1)}
    document = {"source_sha": SHA, "source_tree": TREE, "roles": roles, "market_provider": "IOL_REST",
                "shadow_isolated": True, "iol_reads_per_minute": 120}
    resource_calls = []
    parked_calls = []
    class Clock(datetime):
        @classmethod
        def now(cls, _=None):
            return NOW + timedelta(seconds=elapsed[0])
    monkeypatch.setattr(host, "datetime", Clock)
    monkeypatch.setattr(manager, "check_role", lambda *a: {
        "State": {"Running": True, "OOMKilled": False, "Health": {"Status": "healthy"}}})
    def probe(*args, timeout=None):
        if args[-1] == host.RUNTIME_PROBE:
            now = Clock.now(timezone.utc).isoformat()
            return {"mode": "PRODUCTION_PAPER", "real_orders_sent": 0, "ppi_auth": "NOT_ATTEMPTED",
                    "process_state": "WAITING_MARKET", "session_state": "MARKET_CLOSED", "heartbeat_at": now,
                    "controller": {"schema": "rc6.runtime-child-health.v1", "source_sha": SHA,
                        "candidate_tree_sha": TREE, "market_provider": "IOL_REST", "recorded_at": now,
                        "roles_match": True, "children": children, "fixed_income_sale": observed_sale},
                    "expected_fixed_income_sale": expected_sale,
                    "iol_gateway": {"owner_pid": children["iol_gateway"]["pid"], "reads_per_minute": 120,
                        "registered": {key: children[key]["pid"] for key in ("scanner", "exit_reader")}},
                    "performance_capture": {"source_sha": SHA, "source_tree": TREE, "observed_at": now},
                    "paper_operational_selection": {"source_sha": SHA, "source_tree": TREE, "observed_at": now,
                        "worker_started_at": started.isoformat(), "current_worker_bound": True,
                        "phase": "CLOSED", "state": "PAPER_SELECTION_NOT_DUE",
                        "source_observation_required": False, "at": None, "age_s": None}}
        if args[-1] == host.SHADOW_PARKED_PROBE:
            parked_calls.append(elapsed[0])
            assert not resource_calls
            if published and elapsed[0] % 60 == 0:
                publish(root, receipt(Clock.now(timezone.utc)))
            return host.observe_shadow_parked(root, WORKER, SHA, TREE, at=Clock.now(timezone.utc))
        assert args[-2] == host.RESOURCE_PROBE
        role = args[-1]
        resource_calls.append(role)
        weights = {"observer": 40, "dashboard": 20, "shadow": 10}
        return {"cpu_max": "max 100000", "memory_max": "max", "cpu_weight": weights[role],
                **({"worker": WORKER} if role == "shadow" else {})}
    monkeypatch.setattr(manager.docker, "json", probe)
    def wait(seconds):
        elapsed[0] += seconds
    if not published:
        with pytest.raises(host.Hold, match="RUNTIME_STARTUP_TIMEOUT"):
            manager.postflight(document, started, budget=70, sleep=wait, clock=lambda: elapsed[0])
        assert manager.receipt["shadow_parked"]["status"] == "PENDING"
        assert not resource_calls
        return
    if prior_unsafe:
        with pytest.raises(host.Hold, match="SHADOW_PRIOR_SAFETY_INCIDENT"):
            manager.postflight(document, started, budget=80, sleep=wait, clock=lambda:elapsed[0])
        held = manager.receipt["shadow_parked"]
        assert held["status"] == "READY"  # liveness proved; integrated safety blocked
        assert held["prior_safety_gate"] == "BLOCKED"
        assert held["prior_safety"]["real_orders_sent"] == 1
        assert parked_calls == list(range(0,61,10)) and not resource_calls
        return
    result = manager.postflight(document, started, budget=80, sleep=wait, clock=lambda: elapsed[0])
    assert parked_calls == list(range(0, 61, 10))
    assert resource_calls == list(roles)
    assert result["shadow_parked"]["status"] == "READY"
    assert result["shadow_parked"]["heartbeat_count"] == 2
    assert result["shadow_parked"]["learning_validated"] is False
    assert result["shadow_parked"]["receipt"]["worker_start_ticks"] == WORKER["start_ticks"]
    assert result["orders_guard"] == "BLOCKED"


def test_preopen_parked_requires_actual_calendar_and_rejects_wrong_reason(tmp_path):
    at = datetime(2026, 12, 28, 13, 0, tzinfo=timezone.utc)
    worker = {**WORKER, "started_at": (at - timedelta(seconds=120)).isoformat()}
    root = tmp_path / "shadow"
    publish(root, receipt(at, reason="POSTCLOSE_NOT_DUE", session_date_ar="2026-12-28"))
    row = host.observe_shadow_parked(root, worker, SHA, TREE, at=at)
    assert row["state"] == "PARKED_NOT_DUE"
    assert row["reason"] == "POSTCLOSE_NOT_DUE"
    publish(root, receipt(at, reason="NO_TRADING_SESSION", session_date_ar="2026-12-28"))
    assert host.observe_shadow_parked(root, worker, SHA, TREE, at=at)["state"] == "NO_VERIFICADO"


@pytest.mark.parametrize("case,state,counts", [
    ("absent", "NO_PRIOR_RECEIPT", (None,None,None)),
    ("zero", "PRIOR_SAFE_OBSERVATION", (0,0,"NOT_CALLED")),
    ("orders", "PRIOR_UNSAFE_OBSERVATION", (1,0,"NOT_CALLED")),
    ("provider", "PRIOR_UNSAFE_OBSERVATION", (0,1,"NOT_CALLED")),
    ("routes", "PRIOR_UNSAFE_OBSERVATION", (0,0,"CALLED")),
    ("unknown", "PRIOR_SAFETY_UNKNOWN", (None,0,"NOT_CALLED")),
    ("unknown_zero", "PRIOR_SAFETY_UNKNOWN", (0,0,"NOT_CALLED")),
    ("partial_unsafe", "PRIOR_UNSAFE_OBSERVATION", (1,None,None)),
    ("bad_clock", "PRIOR_SAFETY_UNKNOWN", (0,0,"NOT_CALLED")),
    ("invalid", "PRIOR_SAFETY_UNKNOWN", (None,None,None)),
    ("corrupt", "PRIOR_SAFETY_UNKNOWN", (None,None,None)),
    ("oversized", "PRIOR_SAFETY_UNKNOWN", (None,None,None)),
])
def test_parked_liveness_never_hides_retained_safety_observation(tmp_path, monkeypatch, case, state, counts):
    from rc6_shadow_runtime.daily_work import DailyWork, read_parked
    from rc6_trader_dashboard.projection import Projection
    from rc6_trader_dashboard.components import definition_list
    from rc6_trader_dashboard.view_common import worker_detail
    root = tmp_path/"dynamic-shadow"
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    monkeypatch.setenv("POROTA_SHADOW_RUNTIME_ROOT", str(root))
    status_path = root/"status.json"
    prior = {"status":"FAIL_CLOSED", "as_of":"2026-12-23T21:25:00+00:00",
             "real_orders_sent":0, "provider_requests":0, "real_routes":"NOT_CALLED",
             "safety_observation":"PRIOR_STATUS", "source_freshness_renewed":False,
             "arbitrary_private":"DO_NOT_PUBLISH"}
    if case == "orders":
        prior["real_orders_sent"] = 1
    elif case == "provider":
        prior["provider_requests"] = 1
    elif case == "routes":
        prior["real_routes"] = "CALLED"
    elif case == "unknown":
        prior.update(real_orders_sent=None, safety_observation="NO_VERIFICADO")
    elif case == "unknown_zero":
        prior["safety_observation"] = "NO_VERIFICADO"
    elif case == "partial_unsafe":
        prior.update(real_orders_sent=1, provider_requests=None, real_routes="DO_NOT_PUBLISH", as_of="DO_NOT_PUBLISH")
    elif case == "bad_clock":
        prior["as_of"] = (NOW+timedelta(seconds=1)).isoformat()
    elif case == "invalid":
        prior.update(real_orders_sent=False, provider_requests=0.0, real_routes="DO_NOT_PUBLISH")
    elif case == "oversized":
        prior["arbitrary_private"] *= 50000
    if case == "corrupt":
        root.mkdir()
        status_path.write_text("DO_NOT_PUBLISH")
    elif case != "absent":
        with EvidenceFiles(root) as files:
            files.write("status.json", prior)
    before = status_path.read_bytes() if status_path.exists() else None

    # Actual writer and independently verified liveness, no mocked calendar or runtime reads.
    day = DailyWork(root)
    first_at = NOW-timedelta(seconds=30)
    day.park(first_at)
    first_receipt = read_parked(root,SHA,TREE,first_at)
    worker = {**WORKER, "pid":first_receipt["worker_pid"], "start_ticks":first_receipt["worker_start_ticks"]}
    first = host.observe_shadow_parked(root,worker,SHA,TREE,at=first_at)
    day.park(NOW)
    second = host.observe_shadow_parked(root,worker,SHA,TREE,at=NOW)
    gate = host.classify_shadow_parked(second,first,root=root,source_sha=SHA,source_tree=TREE,
                                     now=NOW,started=NOW-timedelta(minutes=3))
    assert gate["status"] == "READY"  # independently proven liveness only
    assert gate["learning_validated"] is False
    assert gate["prior_safety_gate"] == {
        "PRIOR_UNSAFE_OBSERVATION":"BLOCKED", "PRIOR_SAFE_OBSERVATION":"PRIOR_ZERO_OBSERVED",
        "PRIOR_SAFETY_UNKNOWN":"NO_VERIFICADO", "NO_PRIOR_RECEIPT":"NOT_APPLICABLE",
    }[state]

    p = Projection(SimpleNamespace(path=tmp_path/"paper.db", now=NOW))
    assert p.shadow["state"] == "SHADOW_PARKED_NOT_DUE" and p.shadow_fresh is False
    projection = p.shadow_worker()
    assert projection["state"] == "SHADOW_PARKED_NOT_DUE" and projection["freshness"] == "FRESH"
    html = definition_list(projection, worker_detail(projection))
    assert "seguridad" in html.lower() and "anterior" in html.lower()
    assert "DO_NOT_PUBLISH" not in html
    from rc6_trader_dashboard import views_system
    from rc6_trader_dashboard.navigation import BY_KEY
    from rc6_trader_dashboard.projection import Page
    health = SimpleNamespace(runtime={"heartbeat_freshness":"FRESH", "real_orders_sent":0},
        workers=lambda:Page("worker states",[projection],1,"AVAILABLE"))
    monkeypatch.setattr(views_system,"render_table",lambda *a,**kw:"")
    page = views_system.render(health,BY_KEY["sistema"],"salud")
    if state in ("PRIOR_UNSAFE_OBSERVATION","PRIOR_SAFETY_UNKNOWN"):
        assert projection["code"] in page
    assert "DO_NOT_PUBLISH" not in page

    namespace = {"__name__":"parked_safety_metrics_test"}
    exec(compile(CONTAINER_PROBE,"<rc6-runtime-probe>","exec"),namespace)
    class Clock(datetime):
        @classmethod
        def now(cls, _=None):
            return NOW
    namespace["datetime"] = Clock
    namespace["artifact_root"] = lambda _db: tmp_path
    metrics = namespace["shadow_metrics"](worker,SHA,TREE)
    assert metrics["state"] == "PARKED_NOT_DUE"
    assert metrics["status"]["state"] == "NOT_DUE"
    assert metrics["parked"]["real_orders_sent"] == 0
    assert metrics["learning_validated"] is False and metrics["source_freshness_renewed"] is False
    safety = gate["prior_safety"]
    assert metrics["prior_safety"] == p.shadow["prior_safety"] == safety
    assert safety["state"] == state
    assert safety["scope"] == "LAST_RETAINED_SHADOW_STATUS_NOT_CURRENT"
    assert (safety["real_orders_sent"],safety["provider_requests"],safety["real_routes"]) == counts
    assert "DO_NOT_PUBLISH" not in str(safety)
    assert (status_path.read_bytes() if status_path.exists() else None) == before
