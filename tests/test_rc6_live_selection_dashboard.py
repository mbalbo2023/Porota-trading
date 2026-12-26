"""CLOSED→OPEN, two plans, exact denominators, source clocks and retained PAPER/0 evidence."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from bs_instrument_contracts import FAMILIES
from rc6_dynamic_universe.iol_capacity import cycle_evidence, safe_iol_capacity
from rc6_dynamic_universe.promotion import RuntimeCapacityController
from rc6_shadow_runtime.persistence import EvidenceFiles, LIVE_SELECTION_FILE, LIVE_SELECTION_SCHEMA, digest, read_live_selection
from rc6_shadow_runtime.daily_work import DailyWork
from rc6_shadow_runtime.selection_measurements import DETAIL_ROWS, retain_live_receipt, selection_measurements
from rc6_shadow_runtime.worker import durable_report_view, publish_closed_idle
from rc6_trader_dashboard.datasets import open_capacity_gap, shadow_rows, family_catalog_counts
from rc6_paper_selection_contract import FILE as PAPER_FILE, root as paper_root, operational_report, envelope
from rc6_paper_selection_reader import read_paper_operational_selection, paper_selection_source_identity
from cg_paper_workspace import mark_new_database
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.views_universe import render

OPEN = datetime(2026, 12, 2, 15, 20, 6, tzinfo=timezone.utc)
CLOSED = OPEN - timedelta(hours=18)
SOURCE, TREE = "a" * 40, "b" * 40
KEYS = [[ticker, "ACCIONES", "BYMA", "ARS", "A-24HS"] for ticker in ("HELD", "HOT", "EXCLUDED", "RESERVE")]


def iol_capacity(baskets=(KEYS, KEYS, KEYS), rate_limits=(0, 0, 0)):
    generation = "a" * 64
    budget = {"calls_per_minute": 60, "scanner_batch_limit": 4, "scanner_calls_per_instrument": 3,
              "batches_per_minute": 1, "planned_exit_calls": 2}
    cycles = []
    for number, (keys, rate_limited) in enumerate(zip(baskets, rate_limits)):
        end = OPEN - timedelta(seconds=(2-number)*30)
        start = end - timedelta(seconds=6)
        metrics = {"provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED",
                   "session_generation": generation, "wire_attempts": 12*(number+1),
                   "rate_limited_attempts": rate_limited}
        pairs = [[key, start.isoformat(), (start+timedelta(seconds=1)).isoformat(), end.isoformat(), generation]
                 for key in keys]
        cycles.append({**cycle_evidence(metrics, pairs, budget, complete=True),
                       "started_at": start.isoformat(), "finished_at": end.isoformat()})
    return safe_iol_capacity(cycles, as_of=OPEN)


def make_live(capacity, extra_exclusions=0):
    rows = [
        {"identity": KEYS[0], "state": "HOT", "exit_priority": True, "prospective_hot": False,
         "rejection_reason": ["DEPTH_NO_VERIFICADO"]},
        {"identity": KEYS[1], "state": "HOT", "prospective_hot": True, "rejection_reason": []},
        {"identity": KEYS[2], "state": "DISCOVERY", "rejection_reason": ["SCANNER_CAPACITY"],
         "capacity_rejection": "SHARED_BUDGET_EXHAUSTED"},
        {"identity": ["USD_SAMPLE", "ACCIONES", "BYMA", "USD", "A-24HS"], "state": "DISCOVERY", "rejection_reason": []},
    ]
    rows.extend({**rows[2], "identity": ["OTHER_"+str(i), *KEYS[2][1:]]} for i in range(extra_exclusions))
    plans = {}
    for engine in ("EQUITY_SPOT", "SCALPING"):
        telemetry = [{**row, "strategy": engine, "entry_authority": False, "pipeline": {"STRATEGY_ELIGIBLE": True}} for row in rows]
        if engine == "SCALPING":
            telemetry[1]["signal_shadow"] = {"status": "OBSERVED_NATIVE_SIGNAL", "action": "BUY_CANDIDATE"}
            telemetry[3]["signal_shadow"] = {"status": "OBSERVED_NATIVE_SIGNAL", "action": "HOLD"}
        plans[engine] = {"phase": "OPEN", "telemetry": telemetry, "selected": KEYS[:2], "opened_priority": KEYS[:1],
                         "hot_count": 1, "warm_count": 0, "discovery_count": 2+extra_exclusions,
                         "capacity": capacity, "preopen_digest": "c"*64}
    policy = RuntimeCapacityController(environ={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}).state(OPEN)
    report = {"as_of": OPEN.isoformat(), "engines": plans, "capacity_policy": policy,
              "status": "SHADOW_OBSERVING", "phase": "OPEN", "mode": "SHADOW", "source_database_effect": "READ_ONLY",
              "factual_execution": "NOT_CALLED", "real_routes": "NOT_CALLED", "real_orders_sent": 0, "provider_requests": 0}
    return durable_report_view(report, catalog_ready_count=len(rows)) | {"selection_measurements": selection_measurements(report)}


def publish(root, live):
    with EvidenceFiles(root) as files:
        fingerprint = digest(live)
        receipt = retain_live_receipt(files, live, fingerprint, SOURCE, TREE)
        files.write(LIVE_SELECTION_FILE, {"schema": LIVE_SELECTION_SCHEMA, "report": live, "sha256": fingerprint,
                    "source_sha": SOURCE, "source_tree": TREE, "retained_receipt": receipt})
    return receipt


def paper_capacity(capacity):
    out=dict(capacity)
    if out.get("status")=="SHADOW_RECOMMENDATION":
        out["status"]="PAPER_OPERATIONAL_CAPACITY"
    if out.get("mode")=="SHADOW":
        out["mode"]="PRODUCTION_PAPER"
    return out


def publish_paper(database, live):
    """Exercise actual PAPER envelope + immutable dataset identity."""
    from contextlib import closing
    with closing(sqlite3.connect(database)) as db:
        identity=paper_selection_source_identity(database,db)
    if live.get("mode")!="PRODUCTION_PAPER":
        live.update(source_identity=identity, production_limits_modified=False,
                    runtime_configuration="f"*64, session=OPEN.date().isoformat())
        live.update(operational_report(live))
    with EvidenceFiles(paper_root(database)) as files:
        fingerprint=digest(live)
        receipt=retain_live_receipt(files,live,fingerprint,SOURCE,TREE)
        files.write(PAPER_FILE,envelope(live,receipt,source_sha=SOURCE,source_tree=TREE))
    return receipt


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "shadow"
    for key, value in {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST", "POROTA_SHADOW_RUNTIME_ROOT": str(root),
                       "POROTA_BUILD_SHA": SOURCE, "POROTA_CANDIDATE_TREE_SHA": TREE}.items():
        monkeypatch.setenv(key, value)
    database = tmp_path / "paper.db"
    with sqlite3.connect(database) as db:
        db.executescript("""CREATE TABLE financial_instrument_catalog(instrument_type, last_seen_at);
            CREATE TABLE candidate_identity_v2(instrument_type, can_simulate, status, checked_at);
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode, real_orders_sent);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);""")
        mark_new_database(db)
        db.executemany("INSERT INTO financial_instrument_catalog VALUES(?,?)",
                       [(family, OPEN.isoformat()) for family in FAMILIES])
        db.execute("INSERT INTO candidate_identity_v2 VALUES('BONOS',1,'AVAILABLE',?)", (OPEN.isoformat(),))
        db.execute("INSERT INTO candidate_identity_v2 VALUES('OPCIONES',0,'PAUSED_EXPLICIT',?)", (OPEN.isoformat(),))
    report = {"as_of": CLOSED.isoformat(), "phase": "CLOSED", "status": "SHADOW_OBSERVING",
              "mode": "SHADOW", "real_orders_sent": 0, "real_routes": "NOT_CALLED"}
    status = {**report, "report_digest": digest(report), "configuration_fingerprint": "e"*64}
    with EvidenceFiles(root) as files:
        files.write("status.json", status)
        pointer = files.publish_generation(report, status)
    assert publish_closed_idle(SimpleNamespace(files=EvidenceFiles(root)), CLOSED, pointer["generation_id"])
    # 18:20 ART is before the canonical 18:23 postclose slot. Publish
    # genuine independent liveness, not a newly fresh SHADOW generation.
    DailyWork(root).park(CLOSED)
    return root, database


def test_closed_archive_and_open_selection_share_one_verified_clock_per_request(workspace):
    root, database = workspace
    with Store(database, now=CLOSED) as store:
        projection = Projection(store)
        inactive = projection.shadow_worker()
        assert inactive["state"] == "SHADOW_PARKED_NOT_DUE" and inactive["freshness"] == "FRESH"
        assert inactive["reason"] == "POSTCLOSE_NOT_DUE"
        assert datetime.fromisoformat(inactive["as_of"]) == CLOSED
        assert inactive.get("last_success_at") is None
        assert inactive["detail"]["aprendizaje_validado"] is False
        assert inactive["detail"]["evidencia_mercado_renovada"] is False
        assert projection.shadow_fresh is False
        assert projection.shadow_history["report"]["as_of"] == CLOSED.isoformat()
    live = make_live(iol_capacity(), DETAIL_ROWS)
    publish(root, live)
    with Store(database, now=OPEN) as store:
        assert Projection(store).counts()["HOT"] is None
        assert shadow_rows(Projection(store), "capacity").total is None
    receipt = publish_paper(database, live)
    assert publish_paper(database, live) == receipt
    with Store(database, now=OPEN) as store:
        p = Projection(store)
        worker = p.paper_selection_worker()
        assert worker["state"] == "PAPER_OPERATIONAL_SELECTION" and worker["real_orders_sent"] == 0
        assert worker["as_of"] == worker["last_success_at"] == OPEN.isoformat()
        assert worker["detail"]["autoridad_entrada"] is False
        assert p.shadow_worker()["state"] == "SHADOW_IDLE_MARKET_CLOSED"
        assert p.shadow_worker()["detail"]["hora_archivo"] == CLOSED.isoformat()
        assert worker["detail"]["recibo_selección"] == receipt
        cr = shadow_rows(p, "capacity").rows[0]
        assert (cr["safe_capacity"], cr["hot"], cr["warm"]) == (3, 1, 0)
        assert "baseline_mode" not in cr and "baseline_limit" not in cr
        assert cr["evaluated"] == DETAIL_ROWS+4 and cr["retained"] == 2 and cr["exit_priority_count"] == 1
        counts = p.counts()
        assert (counts["HOT"], counts["EXIT_PRIORITY"], counts["SIGNAL"]) == (1, 1, 1)
        assert counts["EVALUATED"] == DETAIL_ROWS+3 and counts["SIGNAL_EVALUATED"] == 1
        assert Projection(store, {"currency": "USD"}).counts()["SIGNAL"] == 0
        assert Projection(store, {"currency": "USD_CCL"}).counts()["SIGNAL"] is None
        families = family_catalog_counts(p)
        assert set(families) == FAMILIES
        # A PAPER observation cut does not manufacture SHADOW family analytics.
        assert shadow_rows(p,"strategies").state == "NO_VERIFICADO"
        assert families["ETFS"]["catalog_variants"] == 1 and families["ETFS"]["ledger_rows"] == 0
        assert families["OPCIONES"]["paused"] == 1 and families["BONOS"]["ready"] == 1
        assert "evaluated" not in families["ACCIONES"]
        exclusions = shadow_rows(p, "exclusions")
        assert exclusions.total == DETAIL_ROWS*2 and f"{(DETAIL_ROWS+2)*2} evaluaciones" in exclusions.reason
        assert {r["symbol"] for r in exclusions.rows} - {r["symbol"] for r in shadow_rows(p, "opportunities").rows}
        held = next(r for r in shadow_rows(p, "opportunities").rows if r["symbol"] == "HELD")
        assert "posición abierta" in held["priority_kind"] and held["entry_authority"] is False
        assert "evaluaciones con motivos" in render(p, BY_KEY["universo"], "excluidos")
        with EvidenceFiles(paper_root(database)) as files:
            # The current HTTP request retains a single cut even when the writer replaces the selector.
            files.write(PAPER_FILE, {**envelope(live,receipt,source_sha=SOURCE,source_tree=TREE), "sha256": "0"*64})
        assert p.paper_selection_worker()["state"] == "PAPER_OPERATIONAL_SELECTION"
        other = Projection(store)
        assert other.paper_selection_worker()["state"] == "PAPER_SELECTION_DIGEST_MISMATCH"
        assert other.counts()["HOT"] is None
    archived = EvidenceFiles(paper_root(database)/receipt["directory"]).read(receipt["file"])["entries"]
    assert len(archived) == 1
    item = archived[0]
    assert item["selection_digest"] == digest(live)
    assert item["receipt_sha256"] == digest({k:v for k,v in item.items() if k != "receipt_sha256"}) == receipt["sha256"]
    assert item["plans"]["SCALPING"]["retained_total"] == 2


def test_missing_archive_current_live_expiry_failure_and_last_success(workspace, monkeypatch):
    root, database = workspace
    live = make_live(iol_capacity())
    publish_paper(database, live)
    assert read_paper_operational_selection(paper_root(database), as_of=OPEN+timedelta(seconds=121))["reason"] == "PAPER_SELECTION_STALE"
    assert read_paper_operational_selection(paper_root(database), as_of=OPEN-timedelta(seconds=1))["reason"] == "PAPER_SELECTION_FUTURE_CLOCK"
    import rc6_paper_operational_selector as worker
    from threading import Event

    stop = Event()
    class FailedSelector:
        market_provider = "IOL_REST"
        files = EvidenceFiles(paper_root(database))
        def tick(self, *args, **kwargs):
            stop.set()
            raise sqlite3.OperationalError("synthetic failure")

    monkeypatch.setattr(worker, "ShadowRuntime", lambda *args, **kwargs: FailedSelector())
    monkeypatch.setattr(worker.os, "nice", lambda n: None)
    failed_at = OPEN+timedelta(seconds=30)
    worker.run_worker(database, stop, clock_fn=lambda: failed_at)
    with Store(database, now=failed_at) as store:
        row = Projection(store).paper_selection_worker()
        assert row["state"] == "PAPER_SELECTION_ATTEMPT_FAILED" and row["freshness"] != "FRESH"
        assert row["last_success_at"] is None and row["last_attempt_at"] == failed_at.isoformat()
        assert row["as_of"] is None and "synthetic failure" not in str(row)
    live["as_of"] = (failed_at+timedelta(seconds=30)).isoformat()
    publish_paper(database, live)
    with Store(database, now=failed_at+timedelta(seconds=30)) as store:
        recovered = Projection(store).paper_selection_worker()
        assert recovered["state"] == "PAPER_OPERATIONAL_SELECTION" and recovered["last_success_at"] == live["as_of"]
        assert recovered["detail"]["autoridad_entrada"] is False
    monkeypatch.setenv("POROTA_BUILD_SHA", "f"*40)
    assert read_paper_operational_selection(paper_root(database), as_of=failed_at)["reason"] == "PAPER_SELECTION_RELEASE_MISMATCH"


def test_measured_empty_exclusions_stale_rejected_and_future_capacity(workspace):
    root, database = workspace
    cap = paper_capacity(iol_capacity())
    p = SimpleNamespace(now=OPEN)
    plan = {"phase": "OPEN"}
    assert not open_capacity_gap(p, plan, cap)
    assert open_capacity_gap(p, plan, {**cap, "generated_at": (OPEN+timedelta(seconds=1)).isoformat()})
    assert open_capacity_gap(p, plan, {**cap, "expires_at": OPEN.isoformat()})
    rejected = safe_iol_capacity([], as_of=OPEN)
    assert "requiere tres ciclos completos" in open_capacity_gap(p, plan, rejected)
    assert open_capacity_gap(p, plan, {**cap, "evidence_digest": "invalid"})
    with Store(database, now=OPEN) as store:
        assert shadow_rows(Projection(store), "exclusions").total is None
        live = make_live(cap)
        for item in live["engines"].values():
            item["telemetry"] = []
            item["selected"] = item["opened_priority"] = []
        live["selection_measurements"] = selection_measurements(live)
        publish_paper(database, live)
        result = shadow_rows(Projection(store), "exclusions")
        assert result.total == 0 and result.state == "AVAILABLE" and "0 evaluaciones con motivos sobre 0" in result.reason


def test_capacity_drawer_keeps_scanner_and_paper_worker_receipts_when_open_is_blocked(workspace):
    from rc6_trader_dashboard.views_live import render as render_live

    root, database = workspace
    observed_at = (OPEN - timedelta(minutes=18)).isoformat()
    heartbeat = (OPEN - timedelta(seconds=2)).isoformat()
    rejected = {"source": "IOL_REST", "status": "NO_VERIFICADO", "safe_limit": 0,
                "reason_codes": ["IOL_CAPACITY_BUDGET_UNVERIFIED"], "observation": {
                    "observed_at": observed_at, "completed_cycles": 3, "latest_pair_count": 1,
                    "scanner_batch_limit": 0, "calls_per_minute": 120, "planned_exit_calls": 96,
                    "planned_collector_calls": True}}
    publish_paper(database, make_live(rejected))
    with sqlite3.connect(database) as connection:
        connection.execute("""CREATE TABLE intraday_scalping_worker_state
            (id INTEGER PRIMARY KEY, heartbeat_at, state, selected, successful, detail)""")
        connection.execute("INSERT INTO intraday_scalping_worker_state VALUES (1,?,?,?,?,?)",
                           (heartbeat, "RUNNING", 24, 24, json.dumps({"evaluated": [KEYS[0]]})))
    with Store(database, now=OPEN) as store:
        p = Projection(store)
        rows = {row["engine"]: row for row in shadow_rows(p, "capacity").rows}
        equity, scalp = rows["EQUITY_SPOT"], rows["SCALPING"]
        assert "paper_worker" not in equity
        assert scalp["paper_worker"]["state"] == "RUNNING" and scalp["paper_worker"]["as_of"] == heartbeat
        assert [scalp["paper_worker"][key] for key in ("selected", "successful", "evaluated_count")] == [24, 24, 1]
        for row in rows.values():
            assert row["safe_capacity"] is None and row["endpoint_budgets"] is None
            assert row["scanner"] == {"observed_at": observed_at, "age_seconds": 1080, "freshness": "STALE",
                                      "completed_cycles": 3,
                                      "latest_pair_count": 1, "scanner_batch_limit": 0,
                                      "calls_per_minute": 120, "planned_exit_calls": 96}
        html = render_live(p, BY_KEY["en-vivo"], "capacidad")
        assert "IOL_CAPACITY_BUDGET_UNVERIFIED" in html and "Ampliación automática del cupo base" not in html
        assert "Pares de negocio y libro en el último ciclo</dt><dd>1</dd>" in html
        assert "Techo calculado del scanner por lote</dt><dd>0</dd>" in html and "1.080,00" in html
        assert html.count("Estado del worker PAPER de scalping") == 1 and "RUNNING" in html
        assert "Hora de la recomendación OPEN" not in html
        assert "Falta el valor numérico de Pares" not in html


def test_universe_shows_catalog_denominator_and_explains_held_market_filters(workspace):
    from bs4 import BeautifulSoup

    root, database = workspace
    capacity = {"source": "IOL_REST", "status": "NO_VERIFICADO", "safe_limit": 0,
                "reason_codes": ["IOL_CAPACITY_RATE_CONTROL_UNVERIFIED"]}
    live = make_live(capacity)
    for plan in live["engines"].values():
        plan.update(selected=[], opened_priority=[], hot_count=0, warm_count=0)
        for row in plan["telemetry"]:
            row.update(state="DISCOVERY", prospective_hot=False, exit_priority=False)
            row.pop("signal_shadow", None)
    live["selection_measurements"] = selection_measurements(live)
    # Production keeps measured counts, but the bounded PAPER publication
    # carries only selected/opened telemetry (none for this blocked plan).
    for plan in live["engines"].values():
        plan["telemetry"]=[]
    publish_paper(database, live)
    with Store(database, now=OPEN) as store:
        p = Projection(store)
        overview = render(p, BY_KEY["universo"], "resumen")
        assert p.counts()["TRADEABLE"] == 0
        document = BeautifulSoup(overview, "html.parser")
        metrics = {node.h2.get_text(): node.select_one(".metric-value").get_text()
                   for node in document.select(".metric-card")}
        assert metrics["Con filtros de mercado cumplidos"] == metrics["WARM"] == metrics["HOT prospectivos"] == "0"
        assert overview.count("El ajuste de ritmo REST no quedó acreditado.") == 1
        assert "2 variantes del registro de aptitud" in overview
        # Catalog aptitude is a retained registry, not current executable
        # readiness. The independently measured market funnel must lead.
        assert metrics["Aptas según el registro original de catálogo"] == "1"
        assert overview.index("Embudo de observación PAPER en rueda") < overview.index("Aptas según el registro original de catálogo")
        coverage = render(p, BY_KEY["universo"], "coverage")
        assert "/universo/familias" in coverage
        assert "El ajuste de ritmo REST no quedó acreditado." in coverage
        assert "IOL_CAPACITY_RATE_CONTROL_UNVERIFIED" in coverage


@pytest.mark.parametrize("cases,rate_limits,reason,sustained,expected_limit", [
    ((KEYS[:2], KEYS[1:3], KEYS[2:]), (0, 0, 0), "", 0, 1),
    ((KEYS[:2], KEYS[1:2], KEYS[1:3]), (0, 0, 0), "IOL_CAPACITY_INSUFFICIENT_DISTINCT_PAIRS", 1, 0),
    ((KEYS, KEYS, KEYS), (0, 1, 1), "IOL_CAPACITY_RATE_LIMITED", None, 0),
    ((KEYS, KEYS, KEYS), (1, 1, 1), "", 4, 3),
])
def test_iol_capacity_describes_rotating_pairs_and_supplier_wait_independently_of_ppi_baseline(
        workspace, cases, rate_limits, reason, sustained, expected_limit):
    from rc6_trader_dashboard.shell import render as render_shell
    from rc6_trader_dashboard.views_live import render as render_live

    root, database = workspace
    capacity = iol_capacity(cases, rate_limits)
    publish_paper(database, make_live(capacity))
    destination = BY_KEY["en-vivo"]
    with Store(database, now=OPEN) as store:
        p = Projection(store)
        rows = shadow_rows(p, "capacity").rows
        header = render_shell(destination, "resumen", p, "")
        detail = render_live(p, destination, "capacidad")
    assert all(row["scanner"]["latest_pair_count"] == len(cases[-1]) for row in rows)
    assert "Cupo base" not in header and "Cupo base" not in detail
    if reason:
        assert capacity["reason_codes"] == [reason]
        assert all(row["safe_capacity"] is None for row in rows)
        assert rows[0]["state_reason"] in header and reason in detail
    else:
        assert capacity["safe_limit"] == expected_limit
        assert all(row["safe_capacity"] == expected_limit for row in rows)
        assert "data-status='PAPER_OPERATIONAL_CAPACITY'" in header
    if sustained is None:
        assert "IOL registró una espera HTTP 429 dentro de la ventana." in detail
        assert "Identidades con pares sostenidos" not in detail
    else:
        assert all(row["scanner"]["sustained_pair_count"] == sustained for row in rows)
        assert all(row["scanner"]["funded_batch_limit"] == 4 for row in rows)
        assert rows[0]["scanner"]["distinct_pairs_per_cycle"] == " / ".join(str(len(keys)) for keys in cases)
        assert f"Variantes con pares frescos sostenidos en tres ciclos</dt><dd>{sustained}</dd>" in detail


def test_system_evidence_binds_selector_clock_to_the_selection_receipt(workspace):
    from bs4 import BeautifulSoup
    from rc6_trader_dashboard.views_system import render as render_system

    root, database = workspace
    retained = publish_paper(database, make_live(iol_capacity()))
    with Store(database, now=OPEN) as store:
        html = render_system(Projection(store), BY_KEY["sistema"], "evidencia")
    document = BeautifulSoup(html, "html.parser")
    selector = document.select_one("#evidencia-selector-paper")
    archive = document.select_one("#evidencia-archivo-shadow")
    assert selector.select_one("[data-status='PAPER_OPERATIONAL_SELECTION']") is not None
    assert retained["sha256"] in selector.get_text()
    assert OPEN.isoformat() in str(selector) and CLOSED.isoformat() not in str(selector)
    assert archive.select_one("[data-status='HISTORICAL_COHERENT_SHADOW']") is not None
    assert CLOSED.isoformat() in str(archive) and OPEN.isoformat() not in str(archive)
    with Store(database, now=OPEN + timedelta(seconds=121)) as store:
        expired = render_system(Projection(store), BY_KEY["sistema"], "evidencia")
    selector = BeautifulSoup(expired, "html.parser").select_one("#evidencia-selector-paper")
    assert selector.select_one("[data-status='PAPER_SELECTION_STALE']") is not None
    assert CLOSED.isoformat() not in str(selector)


@pytest.mark.parametrize("scenario", ["current", "partial", "legacy", "future_start", "stale", "disconnected"])
def test_scalping_drawer_shows_only_current_ws_scope_totals_and_preserves_cycle(workspace, scenario):
    from rc6_trader_dashboard.views_live import render as render_live

    root, database = workspace
    started = OPEN - timedelta(minutes=8)
    events = {"scope_started_at": started.isoformat(), "status": "OBSERVED",
              "new_events": 1, "confirmed": 0, "pending": 2,
              "scope_totals": {"new_events": 15, "new_when_no_slot": 7, "confirmed": 9,
                               "expired_without_pair": 4, "mature_expired_without_pair": 3, "overflow_samples": 0}}
    if scenario == "partial":
        events["status"] = "PARTIAL"
        events["scope_totals"]["overflow_samples"] = 6
    elif scenario == "legacy":
        events.pop("scope_totals")
    elif scenario == "future_start":
        events["scope_started_at"] = (OPEN + timedelta(seconds=1)).isoformat()
    elif scenario == "disconnected":
        events["status"] = "UNAVAILABLE"
    cut = OPEN - timedelta(minutes=3) if scenario == "stale" else OPEN
    capacity = {**iol_capacity(), "observation": {"observed_at": cut.isoformat(), "sampled_ws_events": events}}
    publish_paper(database, make_live(capacity))
    with Store(database, now=OPEN) as store:
        p = Projection(store)
        html = render_live(p, BY_KEY["en-vivo"], "capacidad")
        scalp = next(row for row in shadow_rows(p, "capacity").rows if row["engine"] == "SCALPING")
    assert "Nuevos negocios WS muestreados en el ciclo</dt><dd>1</dd>" in html
    assert "Negocios muestreados pendientes al corte</dt><dd>2</dd>" in html
    if scenario in ("current", "partial"):
        assert scalp["scanner"]["events"]["scope_started_at"] == started.isoformat()
        assert html.count("Inicio de la medición continua de negocios WS") == 1
        assert "Negocios WS muestreados desde el inicio</dt><dd>15</dd>" in html
        assert "Negocios muestreados sin cupo REST desde el inicio</dt><dd>7</dd>" in html
        assert "Negocios confirmados desde el inicio</dt><dd>9</dd>" in html
        assert "Negocios vencidos sin confirmación desde el inicio</dt><dd>4</dd>" in html
        assert "Negocios vencidos con ventana madura desde el inicio</dt><dd>3</dd>" in html
        overflow = 6 if scenario == "partial" else 0
        assert f"Muestras descartadas por falta de espacio desde el inicio</dt><dd>{overflow}</dd>" in html
    else:
        assert "scope_totals" not in scalp["scanner"]["events"]
        assert "Inicio de la medición continua de negocios WS" not in html
        assert "Negocios confirmados desde el inicio" not in html


@pytest.mark.parametrize("observation,reason", [
    ({}, "no contiene una medición"),
    ({"observed_at": (OPEN + timedelta(seconds=1)).isoformat(), "latest_pair_count": 7}, "hora válida"),
])
def test_capacity_drawer_omits_unbound_observations_and_legacy_limits(workspace, observation, reason):
    root, database = workspace
    capacity = {**iol_capacity(), "observation": observation, "expires_at": OPEN.isoformat()}
    publish_paper(database, make_live(capacity))
    with Store(database, now=OPEN) as store:
        row = shadow_rows(Projection(store), "capacity").rows[0]
        assert reason in row["scanner"]["reason"]
        assert "latest_pair_count" not in row["scanner"] and row["safe_capacity"] is None
        assert row["capacity_pairs"] is None and row["capacity_cycles"] is None


def test_opened_position_preserves_exit_priority_without_consuming_a_second_hot_slot():
    from rc6_dynamic_universe.common import identity
    from tests.test_rc6_dynamic_orchestrator import OPEN as START, catalog, obs, plan

    assets = catalog(8)
    held = identity(assets[0])
    previous = plan(assets, opened=[held])
    for minute in (1, 2, 3):
        at = START + timedelta(minutes=minute)
        previous = plan(assets, at, previous=previous, opened=[held],
                        observations=[obs(assets[0], at), obs(assets[1], at)])
    assert previous["selected"].count(held) == 1
    rows = previous["telemetry"]
    held_row = next(row for row in rows if tuple(row["identity"]) == held)
    assert held_row["state"] == "HOT" and held_row["exit_priority"] and not held_row["prospective_hot"]
    assert previous["hot_count"] == sum(row["prospective_hot"] for row in rows)
    no_capacity = plan(assets, at, opened=[held], cap={"status": "NO_VERIFICADO", "safe_limit": 0})
    held_row = next(row for row in no_capacity["telemetry"] if tuple(row["identity"]) == held)
    assert no_capacity["hot_count"] == 0 and no_capacity["selected"] == [held]
    assert held_row["capacity_rejection"] == "NO_OPEN_RECOMMENDATION"
    assert held_row["entry_authority"] is False
