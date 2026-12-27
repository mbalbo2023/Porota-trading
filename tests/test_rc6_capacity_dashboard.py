"""PAPER family capacity is measured independently of both SHADOW selectors."""
from datetime import timedelta
import json
import sqlite3

from bs4 import BeautifulSoup
import pytest

from bs_instrument_contracts import FAMILIES
from rc6_futures_visor import CONTRACTS
from rc6_trader_dashboard import views_live, views_universe
from rc6_trader_dashboard.capacity import capacity_by_family
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.paper_evidence import decision_terms
from rc6_trader_dashboard.projection import Projection, Store
from tests.test_rc6_live_selection_dashboard import OPEN, SOURCE, TREE, iol_capacity, make_live, publish_paper, workspace


def _cycle(database, **overrides):
    scan = {"source_sha": SOURCE, "source_tree": TREE, "complete": True,
            "eligible": {"BONOS": 20, "ACCIONES": 15, "ETFS": 3},
            "selected": {"BONOS": 2, "ACCIONES": 1}, "reads_started": {"BONOS": 1, "ACCIONES": 1},
            "fresh_pairs": {"BONOS": 1, "ACCIONES": 1},
            "scanner_turns": {"BONOS": {"OBSERVATION_ONLY": 1, "DEFERRED": 1, "DECISIONS": 1},
                              "ACCIONES": {"ENTRY_EVALUATION": 1, "DECISIONS": 1}},
            "outcomes": [{"request": ["AL30", "BONOS", "A-24HS"], "first_veto": "OBSERVATION_NO_SIGNAL_BUDGET",
                          "budget_cause": "IOL_SPECIALIZED_TURN_UNAVAILABLE"},
                         {"request": ["GGAL", "ACCIONES", "A-24HS"], "first_veto": "BASELINE_SCORE_THRESHOLD"}],
            **overrides}
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE IF NOT EXISTS universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at,finished_at,detail)")
        db.execute("INSERT INTO universe_cycle_metrics VALUES(NULL,?,?,?)",
                   ((OPEN - timedelta(seconds=7)).isoformat(), OPEN.isoformat(), json.dumps({"paper_family_scan": scan})))


def _dedicated(database, *, bad=False):
    now = OPEN.isoformat()
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE intraday_scalping_worker_state(id INTEGER PRIMARY KEY,heartbeat_at,state,detail,real_orders_sent);
            CREATE TABLE paper_caucion_cash_sweep_state(id INTEGER PRIMARY KEY,heartbeat_at,code,real_orders_sent);
            CREATE TABLE paper_events(id INTEGER PRIMARY KEY,event_at,source,event_type,detail);
            CREATE INDEX idx_rc6_paper_event_type_at_jd ON paper_events(event_type,julianday(event_at));""")
        db.execute("INSERT INTO intraday_scalping_worker_state VALUES(1,?,'RUNNING',?,?)", (now, json.dumps({
            "evaluated": [["GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"]], "incomplete": False,
            "source": "IOL_WS_TRADE_TS", "evaluated_at": now, "evaluated_count": 1,
            "reason": "IOL_SCALPING_EVALUATING"}), int(bad)))
        db.execute("INSERT INTO paper_caucion_cash_sweep_state VALUES(1,?,'SWEEP_WINDOW_NOT_OPEN',?)", (now, int(bad)))
        db.execute("INSERT INTO paper_events VALUES(NULL,?,'PRODUCTION_PAPER','FCI_PAPER_TICK',?)", (now, json.dumps({
            "release": [SOURCE, "c"*40 if bad else TREE], "worker": "caucion_cash_sweep", "real_routes_used": [],
            "evaluated_at": now, "state": "HOLD", "code": "FCI_NATIVE_INVENTORY_INVALID"})))
        db.execute("INSERT INTO paper_events VALUES(NULL,?,'PRODUCTION_PAPER','A3_FUTURES_PAPER_SOURCE',?)",
                   (now, json.dumps({"state": "OBSERVED", "observed_contracts": ["bad" if bad else next(iter(CONTRACTS))]})))


@pytest.mark.parametrize("view,route,tab", [(views_live, "en-vivo", "capacidad"),
                                           (views_universe, "universo", "discovery")])
def test_all_family_disclosures_separate_native_measurements_from_shadow(workspace, view, route, tab):
    root, database = workspace
    _cycle(database)
    _dedicated(database)
    root.mkdir(exist_ok=True)
    (root / "CURRENT.json").write_text('{"generation_id":"retired-canary"}')
    with Store(database, now=OPEN) as store:
        unqualified = BeautifulSoup(view.render(Projection(store), BY_KEY[route], tab), "html.parser")
    assert "PAPER_SELECTION_NOT_PUBLISHED" in unqualified.select_one("#main-table-panel").text
    publish_paper(database, make_live(iol_capacity()))
    with Store(database, now=OPEN) as store:
        page = BeautifulSoup(view.render(Projection(store), BY_KEY[route], tab), "html.parser")
    panel = page.select_one("#paper-capacity")
    assert {row["id"] for row in panel.select("details")} == {"capacity-" + f for f in FAMILIES}
    assert len(page.select("table")) == 1 and page.select_one("#main-table")
    assert "selección PAPER" in page.select_one("#main-table-panel").text
    assert page.select("#main-table tr[data-row] button[data-detail-dialog]")
    assert "Admisión PAPER de rueda" in panel.text
    assert "Tres límites distintos" in panel.text
    assert "Lecturas:" in panel.text and "Posiciones:" in panel.text and "Riesgo y capital:" in panel.text
    assert panel.select_one("a[href='/riesgo/limites']") and panel.select_one("a[href='/en-vivo/posiciones']")
    assert panel.text.count("Escáner IOL compartido") == 7 and panel.text.count("Circuito propio") == 3
    bonds = panel.select_one("#capacity-BONOS")
    assert "Renta fija" in bonds.text and "paper_family_scan" in bonds.text
    assert "observación" in bonds.text and "presupuesto de señal" in bonds.text and "postergadas" in bonds.text
    assert "Sin turno de entrada para el motor especializado" in bonds.text and "evaluación de entrada" not in bonds.text
    assert "Scalping" not in bonds.text and "family=BONOS" in bonds.a["href"]
    stocks = panel.select_one("#capacity-ACCIONES").text
    assert "evaluación de entrada" in stocks and "debajo del umbral" in stocks
    assert "Scalping PAPER" in stocks and "intraday_scalping_worker_state" in stocks and "Scalping · evaluadas 1" in stocks
    assert "Fuera de la selección" in panel.select_one("#capacity-ETFS").text
    assert "FCI_NATIVE_INVENTORY_INVALID" in panel.select_one("#capacity-FCI").text
    assert "Libro actual sin acreditar" in panel.select_one("#capacity-FUTUROS").text
    assert "ventana de colocación está cerrada" in panel.select_one("#capacity-CAUCIONES").text


@pytest.mark.parametrize("condition", ["stale", "future", "tree", "sha", "malformed"])
def test_unverified_cuts_do_not_fall_back_to_older_measurements_or_fabricate_zeros(workspace, condition):
    _, database = workspace
    _cycle(database)
    _cycle(database, **{"tree": {"source_tree": "c"*40}, "sha": {"source_sha": "d"*40}}.get(condition, {}))
    if condition == "malformed":
        with sqlite3.connect(database) as db:
            db.execute("UPDATE universe_cycle_metrics SET detail='not JSON' WHERE id=2")
    now = OPEN + timedelta(seconds={"stale": 181, "future": -1}.get(condition, 0))
    with Store(database, now=now) as store:
        rows = {r["family"]: r for r in capacity_by_family(Projection(store)).rows}
        assert not store.errors
    assert rows["ACCIONES"]["measurement"] == "Sin medición vigente"
    assert "causes" not in rows["BONOS"]
    assert "Sin desglose" in rows["OPCIONES"]["turns"]


def test_partial_cycle_unreconciled_turns_and_invalid_independent_evidence(workspace):
    _, database = workspace
    _cycle(database, complete=False, hold_reason="SCANNER_INFEASIBLE", eligible=None,
           reads_started={"BONOS": False}, fresh_pairs={"BONOS": -1},
           scanner_turns={"BONOS": {"ENTRY_EVALUATION": 8}})
    _dedicated(database, bad=True)
    with Store(database, now=OPEN) as store:
        sql = []
        store.connection.set_trace_callback(sql.append)
        page = capacity_by_family(Projection(store))
        assert not store.errors
    assert "Corte parcial" in page.reason and "sin capacidad acreditada" in page.reason
    rows = {r["family"]: r for r in page.rows}
    assert rows["BONOS"]["measurement"] == "Selección 2"
    assert "Sin desglose" in rows["BONOS"]["turns"]
    assert "Sin evaluación" in rows["FCI"]["measurement"] and "Sin cambio" in rows["FUTUROS"]["measurement"]
    assert "Falta un latido" in rows["ACCIONES"]["scalping"] and "Sin latido" in rows["CAUCIONES"]["measurement"]
    assert not any(any(name in stmt for name in ("financial_instrument_catalog", "paper_decisions", "market_snapshots"))
                   for stmt in sql)
    assert all("LIMIT 1" in stmt for stmt in sql if "FROM paper_events" in stmt or "FROM universe_cycle_metrics" in stmt)


@pytest.mark.parametrize("code", ["COLD_DISCOVERY_NO_SIGNAL_BUDGET", "OBSERVATION_NO_SIGNAL_BUDGET"])
def test_observation_labels_keep_real_diagnostic_signal_separate_from_paper_authority(code):
    quote = {"symbol": "GGAL", "asset_class": "ACCIONES", "market": "BYMA", "currency": "ARS",
             "settlement": "A-24HS", "observed_at": OPEN.isoformat()}
    row = {"symbol": "GGAL", "action": "HOLD", "reason": code, "decided_at": OPEN.isoformat(), "score": 0}
    decision_terms(row, {}, {}, {"quote_used": quote})
    assert row["result_display"] == "OBSERVATION_ONLY" and row["signal"] == "NOT_EVALUATED" and row["score"] is None
    assert "Observación sin presupuesto de señal" in row["first_filter"]
    row["reason"] = "IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY"
    decision_terms(row, {}, {}, {"quote_used": quote, "inputs_used": {
        "scanner_opening_block_reason": code, "observed_signal": {"action": "BUY", "score": "0.72"}}})
    assert row["signal"] == "BUY" and row["score"] == "0.72" and row["action"] == "HOLD"
    assert "Observación sin presupuesto de señal" in row["first_filter"]


@pytest.mark.parametrize("code", ["EXIT_READER_FUTURE", "EXIT_SUPERVISOR_FUTURE"])
def test_future_heartbeats_are_explained_as_clock_conflicts(code):
    row = {"symbol": "GGAL", "action": "HOLD", "reason": code}
    decision_terms(row, {}, {}, {})
    assert "posterior al control de admisión" in row["first_filter"]


@pytest.mark.parametrize(("selected", "started", "fresh"), [(1, 2, 1), (2, 1, 2), (1, None, 2)])
def test_inconsistent_read_counters_cannot_be_presented_as_measured_capacity(workspace, selected, started, fresh):
    _, database = workspace
    _cycle(database, selected={"ACCIONES": selected},
           reads_started={"ACCIONES": started}, fresh_pairs={"ACCIONES": fresh},
           scanner_turns={"ACCIONES": {"ENTRY_EVALUATION": selected}})
    with Store(database, now=OPEN) as store:
        row = next(r for r in capacity_by_family(Projection(store)).rows if r["family"] == "ACCIONES")
    assert "no concilian" in row["measurement"]
    assert "Pares frescos" not in row["measurement"]
    assert "Falta evidencia" in row["admission"]
    assert "causes" not in row


def test_buy_signals_and_fills_are_distinct_from_turns_and_all_published_causes_are_visible(workspace):
    _, database = workspace
    reasons = ["CAUSE_A", "CAUSE_B", "CAUSE_C", "CAUSE_D"]
    _cycle(database, eligible={"BONOS": 4}, selected={"BONOS": 5}, reads_started={"BONOS": 4},
           fresh_pairs={"BONOS": 4}, scanner_turns={"BONOS": {"ENTRY_EVALUATION": 4,
           "POSITION_MANAGEMENT": 1, "DECISIONS": 4, "OBSERVED_BUY": 4, "NATIVE_BUY": 3, "BUY_SIMULATED": 1}},
           outcomes=[{"request": [f"B{i}", "BONOS", "A-24HS"], "first_veto": code}
                     for i, code in enumerate(reasons)])
    with Store(database, now=OPEN) as store:
        row = next(r for r in capacity_by_family(Projection(store)).rows if r["family"] == "BONOS")
    # Existing position management can exceed the currently eligible catalogue.
    assert "Universo 4" in row["measurement"] and "Selección 5" in row["measurement"]
    assert "señales BUY observadas 4" in row["admission"]
    assert "decisiones nativas BUY 3" in row["admission"]
    assert "compras PAPER simuladas 1" in row["admission"]
    assert all(code in row["causes"] for code in reasons)


def test_unreconciled_buy_counts_are_not_displayed_as_valid(workspace):
    _, database = workspace
    _cycle(database, scanner_turns={"ACCIONES": {"ENTRY_EVALUATION": 1, "DECISIONS": 1,
                                                 "NATIVE_BUY": 1, "BUY_SIMULATED": 2}})
    with Store(database, now=OPEN) as store:
        row = next(r for r in capacity_by_family(Projection(store)).rows if r["family"] == "ACCIONES")
    assert "contadores de decisión y compra no concilian" in row["admission"]
    assert "compras PAPER simuladas 2" not in row["admission"]


@pytest.mark.parametrize("condition", ["valid", "wrong_sum", "future", "wrong_release", "bool", "preview"])
def test_global_position_capacity_receipt_scope_and_release(workspace, condition):
    from rc6_trader_dashboard.capacity import _last_position_capacity
    _, database = workspace
    lineage = {"source_status": "FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED",
               "git_sha": SOURCE, "candidate_tree_sha": TREE}
    snapshot = {"spot": 1, "futures": 2, "funds": 3, "total": 6, "cap": 10, "as_of": OPEN.isoformat()}
    if condition == "wrong_sum":
        snapshot["total"] = 7
    elif condition == "future":
        snapshot["as_of"] = (OPEN + timedelta(seconds=1)).isoformat()
    elif condition == "wrong_release":
        lineage["candidate_tree_sha"] = "c"*40
    elif condition == "bool":
        snapshot["spot"] = True
    kind = "emergency_position_preview" if condition == "preview" else "emergency_position_locked"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE trade_gate_evaluations (id INTEGER PRIMARY KEY,detail_json)")
        db.execute("INSERT INTO trade_gate_evaluations VALUES(1,?)",
                   (json.dumps({"performance_lineage": lineage, kind: snapshot}),))
    with Store(database, now=OPEN) as store:
        result = _last_position_capacity(Projection(store))
        assert not store.errors
    if condition in ("valid", "preview"):
        assert "6/10 posiciones antes del intento" in result and "margen técnico de ese control 4" in result
        assert "No acredita el cupo disponible ahora" in result
        assert ("control preliminar" if condition == "preview" else "control transaccional") in result
    else:
        assert "6/10" not in result and ("no concilia" in result or "no acredita" in result)


def test_global_capacity_block_codes_explain_actual_scope():
    from rc6_trader_dashboard.paper_evidence import HOLD_REASONS
    assert "Spot, Futuros y FCI" in HOLD_REASONS["EMERGENCY_POSITION_CAP"]
    assert "configuración" in HOLD_REASONS["EMERGENCY_POSITION_CAP_CONFIG_INVALID"]
    assert "evento de apertura" in HOLD_REASONS["FCI_POSITION_LEDGER_UNVERIFIED"]
