"""Regresiones de reloj, fuente temporal, ledger y procesos de salidas paper."""
import json
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from be_paper_engine import D, PaperBroker, PaperStore, STRATEGY_VERSION
from bm_exit_supervisor import PositionExitSupervisor, admission_error
from bq_exit_policy import PaperSessionPolicy
from bv_paper_runtime import (ChildProcesses, collect_exit_books, run_clock, run_reader,
                              _reader_status_write, _best_effort_runtime_event,
                              _best_effort_supervisor_heartbeat)
from test_production_paper_v1634 import quote
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors
import bf_production_paper_observer as observer


def key(p):
    return tuple(p[k] for k in ("symbol","asset_class","settlement","currency","market"))


@pytest.fixture
def position(tmp_path, reviewed_spot_sectors):
    store = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(store)
    q = quote(at="2026-08-28T11:00:00-03:00")
    assert broker._open(q,D("0.8"),{})[0]
    return broker, store.open_positions()[0], q


@pytest.mark.parametrize("changes,code", [
    ({"book_at": None}, "BOOK_TIME_MISSING"),
    ({"book_at": "2026-08-28T10:55:00-03:00"}, "BOOK_STALE"),
    ({"book_at": "2026-08-28T11:00:01-03:00"}, "BOOK_TIME_FUTURE"),
    ({"book_at": "2026-08-28T11:00:00"}, "INVALID_OR_NAIVE_TIMESTAMP"),
    ({"trade_at": None}, "TRADE_TIME_MISSING"),
    ({"last_kind": "MIDPOINT"}, "LAST_IS_NOT_A_TRADE"),
    ({"observed_at": "2026-08-28T11:00:01-03:00"}, "RECEIPT_STALE_OR_FUTURE"),
])
def test_no_rejuvenece_datos_con_hora_de_recepcion(tmp_path,changes,code):
    q = replace(quote(at="2026-08-28T11:00:00-03:00"),**changes)
    at = "2026-08-28T11:00:00-03:00"
    assert q.time_error(at,require_trade=True) == code
    broker = PaperBroker(PaperStore(str(tmp_path / "p.db")),clock_fn=lambda: at)
    assert not broker._open(q,D("0.8"),{})[0]


def test_libro_fresco_permite_salir_con_ultimo_negocio_antiguo(position):
    broker,p,q = position
    q = quote(price="110",at="2026-08-28T11:01:00-03:00")
    q = replace(q,trade_at="2026-08-27T15:00:00-03:00")
    assert q.time_error(q.observed_at,require_trade=True) == "TRADE_STALE"
    assert broker._close(p,q,"TEST")


def test_normalizador_conserva_fechas_y_no_fabrica_negocio():
    source = "2026-08-28T14:00:00Z"
    q = observer.normalize_quote("GGAL","ACCIONES","A-24HS",{},
        {"date": source,"bids":[{"price":99,"quantity":10}],"offers":[{"price":101,"quantity":10}]})
    assert q.last == 0 and q.last_kind == "UNAVAILABLE"
    assert q.book_at == source and q.trade_at is None


def test_senal_excluye_duplicados_y_datos_no_disponibles_al_decidir(tmp_path):
    store = PaperStore(str(tmp_path / "p.db"))
    q = quote()
    for _ in range(9):
        store.add_quote(q)
    store.add_quote(replace(quote(minute=1),observed_at=quote(minute=3).observed_at))
    store.add_quote(replace(quote(minute=2),last_kind="MIDPOINT"))
    assert PaperBroker(store).decide(q)[3]["samples"] == 1
    assert store.signal_prices(q,quote(minute=2).observed_at) == [D(100)]


def test_demora_previa_no_ejecuta_con_cotizacion_vieja_y_ia_off(tmp_path):
    """RC6: la frescura se revalida al admitir, sin depender de IA intradiaria."""
    store = PaperStore(str(tmp_path / "p.db"))
    q = quote(minute=7)
    clock = [q.observed_at]
    broker = PaperBroker(
        store,
        ai_gate=None,
        require_ai=False,
        ai_mode="OFF",
        economics_mode="BINDING",
        clock_fn=lambda: clock[0],
    )
    store.add_quote(q)
    clock[0] = quote(minute=10).observed_at

    opened, reason, paper_id = broker._open(q, D("0.9"), {})

    assert opened is False
    assert paper_id is None
    assert "STALE" in reason
    assert not store.open_positions()


def test_max_hold_sin_datos_persiste_y_se_ejecuta_despues_de_reiniciar(position):
    broker,p,q = position
    at = "2026-08-28T14:01:00-03:00"
    sup = PositionExitSupervisor(broker,clock_fn=lambda:at)
    assert sup.tick({})[0].state == "EXIT_PENDING_NO_QUOTE"
    fresh = quote(at=at)
    restarted = PaperBroker(PaperStore(broker.store.path))
    sup = PositionExitSupervisor(restarted,clock_fn=lambda:at,max_hold_minutes=999)
    result = sup.tick({key(p):fresh})[0]
    assert result.state == "CLOSED" and result.cause == "MAX_HOLD_PAPER"
    assert sup.tick({key(p):fresh}) == []
    with broker.store.connect() as c:
        assert c.execute("SELECT state FROM paper_exit_intents").fetchone()[0] == "CLOSED"
        assert c.execute("SELECT COUNT(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == 1


@pytest.mark.parametrize("received_during_read", [True, False], ids=["fresh", "future"])
def test_exit_uses_the_clock_after_reading_the_persisted_book(position, monkeypatch, received_during_read):
    broker, opened, _ = position
    started_at = datetime.fromisoformat("2026-08-28T11:01:00-03:00")
    decision_at = started_at + timedelta(milliseconds=80)
    received_at = started_at + timedelta(milliseconds=40 if received_during_read else 150)
    q = replace(quote(price="90", at=started_at.isoformat()), observed_at=received_at.isoformat())
    clock = [started_at]
    reading_exit_book = False
    positions_original = broker.store.exit_positions
    read_original = broker.store.latest_quote

    def arm_book_publication():
        nonlocal reading_exit_book
        positions = positions_original()
        reading_exit_book = True
        return positions

    def read_with_concurrent_publication(position):
        nonlocal reading_exit_book
        if reading_exit_book:
            reading_exit_book = False
            assert position["paper_id"] == opened["paper_id"]
            broker.store.add_quote(q)
            clock[0] = decision_at
        return read_original(position)

    monkeypatch.setattr(broker.store, "exit_positions", arm_book_publication)
    monkeypatch.setattr(broker.store, "latest_quote", read_with_concurrent_publication)
    result = PositionExitSupervisor(broker, clock_fn=lambda: clock[0]).tick()[0]

    with broker.store.connect() as db:
        fills = db.execute(
            "SELECT filled_at FROM paper_fills WHERE paper_id=? AND side='SELL_SIMULATED'",
            (opened["paper_id"],),
        ).fetchall()
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0
    if received_during_read:
        assert (result.state, result.cause) == ("CLOSED", "STOP_PAPER")
        assert len(fills) == 1 and datetime.fromisoformat(fills[0][0]) == decision_at
    else:
        assert (result.state, result.reason) == ("WATCH_STALE_QUOTE", "RECEIPT_STALE_OR_FUTURE")
        assert fills == []


def test_stop_sin_profundidad_no_se_olvida_cuando_recupera_precio(position):
    broker,p,_ = position
    clock = ["2026-08-28T11:01:00-03:00"]
    sup = PositionExitSupervisor(broker,clock_fn=lambda:clock[0])
    illiquid = quote(price="90",bid_size="0",at=clock[0])
    result = sup.tick({key(p):illiquid})[0]
    assert (result.state,result.cause) == ("EXIT_PENDING_NO_LIQUIDITY","STOP_PAPER")
    assert broker.store.open_positions()
    clock[0] = "2026-08-28T11:02:00-03:00"
    recovered = quote(at=clock[0])
    assert sup.tick({key(p):recovered})[0].state == "CLOSED"
    assert broker.store.recent_closed()[0]["close_reason"] == "STOP_PAPER"



@pytest.mark.parametrize("source", ["legacy", "iol_quote", "iol_environment"])
@pytest.mark.parametrize("liquid", [True, False])
@pytest.mark.parametrize("fault", ["event", "calculation"])
def test_take_profit_shadow_failure_cannot_veto_exit(position, monkeypatch, source, liquid, fault):
    import rc6_cost_settlement_takeprofit_shadow as diagnostic

    broker, opened, _ = position
    at = "2026-08-28T11:01:00-03:00"
    q = quote(price=str(D(opened["target_price"]) + 1), at=at,
              bid_size="100000" if liquid else "0")
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    if source == "iol_quote":
        q = replace(q, metadata_source="IOL_REST")
    elif source == "iol_environment":
        monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")

    real_diagnostic = diagnostic.net_take_profit
    calls = []
    events = []
    def counted_diagnostic(*args, **kwargs):
        calls.append(True)
        if fault == "calculation":
            raise RuntimeError("optional diagnostic failed")
        return real_diagnostic(*args, **kwargs)
    monkeypatch.setattr(diagnostic, "net_take_profit", counted_diagnostic)
    original_event = broker.store.event
    def fail_observational_event(kind, *args, **kwargs):
        if kind.startswith("TAKE_PROFIT_SHADOW"):
            events.append(kind)
            raise sqlite3.OperationalError("database is locked")
        return original_event(kind, *args, **kwargs)
    monkeypatch.setattr(broker.store, "event", fail_observational_event)

    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: at)
    result = supervisor.supervise(opened, q, at)
    assert (result.state, result.cause) == (
        "CLOSED" if liquid else "EXIT_PENDING_NO_LIQUIDITY", "TAKE_PROFIT_PAPER")
    assert calls == ([True] if source == "legacy" else [])
    assert events == (["TAKE_PROFIT_SHADOW"] if source == "legacy" and fault == "event" else [])
    with broker.store.connect() as db:
        trigger = db.execute("SELECT cause,bid,threshold_price FROM paper_exit_triggers WHERE paper_id=?",
                             (opened["paper_id"],)).fetchone()
        assert tuple(trigger) == ("TAKE_PROFIT_PAPER", str(q.bid), opened["target_price"])
        evidence = json.loads(db.execute("""SELECT evidence_json FROM paper_exit_assessments
            WHERE paper_id=? AND phase='ORIGINAL'""", (opened["paper_id"],)).fetchone()[0])
        if source != "legacy":
            assert evidence["take_profit_shadow"] == {"state": "NO_VERIFICADO",
                "reason": "TAKE_PROFIT_SHADOW_NOT_RUN_INLINE", "entry_authority": False}
        else:
            assert evidence["take_profit_shadow"] == {"state": "NO_VERIFICADO",
                "reason": "TAKE_PROFIT_SHADOW_OBSERVATION_FAILED", "entry_authority": False,
                "error": "OperationalError" if fault == "event" else "RuntimeError"}
        assert db.execute("SELECT COUNT(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == int(liquid)
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0

def test_ronda_antigua_no_sustituye_una_intencion_vigente(position):
    broker, p, _ = position
    pending_at = "2026-08-28T11:02:00-03:00"
    stale_at = "2026-08-28T11:01:00-03:00"
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: pending_at,
                                        close_fn=lambda *args, **kwargs: pytest.fail("Ronda anterior intentó ejecutar"))
    pending = quote(price="90", bid_size="0", at=pending_at)
    assert supervisor.supervise(p, pending, pending_at).state == "EXIT_PENDING_NO_LIQUIDITY"
    older = supervisor.supervise(p, quote(at=stale_at), stale_at)
    assert (older.state, older.cause) == ("WATCH_OUT_OF_ORDER_EVALUATION", "STOP_PAPER")
    with broker.store.connect() as db:
        intent = db.execute("SELECT state,due_at,supervised_at FROM paper_exit_intents WHERE paper_id=?",
                            (p["paper_id"],)).fetchone()
        assert tuple(intent) == ("EXIT_PENDING_NO_LIQUIDITY", pending_at, pending_at)
        assert {r[0] for r in db.execute("SELECT evaluated_at FROM paper_exit_assessments")} == {pending_at}


@pytest.mark.parametrize("mode", ["false","true_without_fill","exception"])
def test_callback_sin_fill_nunca_se_declara_cerrado(position,mode):
    broker,p,_ = position
    q = quote(price="90",minute=1,at="2026-08-28T11:01:00-03:00")
    def callback(*args,**kwargs):
        if mode == "exception":
            raise RuntimeError("fixture")
        return mode == "true_without_fill"
    sup = PositionExitSupervisor(broker,clock_fn=lambda:q.observed_at,close_fn=callback)
    v = sup.tick({key(p):q})[0]
    assert v.state == "EXIT_PENDING_EXECUTION"
    assert len(broker.store.open_positions()) == 1
    with broker.store.connect() as c:
        assert c.execute("SELECT attempts FROM paper_exit_intents").fetchone()[0] == 1


@pytest.mark.parametrize("at",["2026-08-28T17:05:00-03:00",
                              "2026-08-29T11:00:00-03:00","2027-08-30T11:00:00-03:00"])
def test_no_fabrica_fill_con_mercado_cerrado_ni_calendario_desconocido(position,at):
    broker,p,_ = position
    broker.session_policy = PaperSessionPolicy()
    q = quote(price="90",at=at)
    sup = PositionExitSupervisor(broker,clock_fn=lambda:at,session_policy=broker.session_policy)
    assert sup.tick({key(p):q})[0].state == "EXIT_PENDING_MARKET_CLOSED"
    assert not broker._close(p,q,"TEST",as_of=at)


def test_1655_sigue_dentro_de_rueda_y_un_stop_puede_cerrar(position):
    broker,p,_ = position
    at = "2026-08-28T16:55:00-03:00"
    broker.session_policy = PaperSessionPolicy()
    q = quote(price="90",at=at)
    sup = PositionExitSupervisor(broker,clock_fn=lambda:at,session_policy=broker.session_policy)
    verdict = sup.tick({key(p):q})[0]
    assert verdict.state == "CLOSED"
    assert verdict.cause == "EOD_PAPER"


def test_eod_no_aplica_a_cauciones_ni_futuros_y_frena_entradas_spot(position):
    broker,p,_ = position
    policy = PaperSessionPolicy()
    at = "2026-08-28T16:30:00-03:00"
    assert policy.admission_error(quote(at=at),at) == "EOD_NO_NEW_ENTRIES"
    assert policy.execution_error(quote(at=at),at) == ""
    assert not policy.exit_due(p | {"asset_class":"CAUCIONES"},at)
    assert not policy.exit_due(p | {"asset_class":"FUTUROS","market":"ROFEX"},at)


def test_option_session_is_t0_and_uses_expiry_day_1530_cutoff(position):
    from bs_instrument_contracts import InstrumentContract
    from dataclasses import replace
    policy=PaperSessionPolicy()
    contract=InstrumentContract(
        "GFGC7000OC","OPCIONES","ARS","BYMA","INMEDIATA",
        D("100"),D("1"),"IOL_OPTIONS_CHAIN+BYMA",
        expires_at="2026-10-16T15:30:00-03:00",
        underlying="GGAL",strike=D("7000"),option_right="CALL")
    q=replace(
        quote(at="2026-10-16T14:59:00-03:00"),
        symbol="GFGC7000OC",asset_class="OPCIONES",settlement="INMEDIATA",
        contract=contract)
    assert policy.execution_error(q,q.observed_at) == ""
    assert policy.admission_error(q,q.observed_at) == ""
    at="2026-10-16T15:00:00-03:00"
    assert policy.admission_error(q,at) == "EOD_NO_NEW_ENTRIES"
    option_position=position[1] | {
        "symbol":"GFGC7000OC","asset_class":"OPCIONES","settlement":"INMEDIATA",
        "features_json":json.dumps({"financial_contract":{
            "expires_at":"2026-10-16T15:30:00-03:00"}}),
        "opened_at":"2026-10-16T11:00:00-03:00",
    }
    assert policy.exit_due(option_position,"2026-10-16T15:20:00-03:00")
    assert policy.execution_error(q,"2026-10-16T15:30:00-03:00") == "OPTION_EXPIRED"


def test_option_without_aware_expiry_never_enters_session(position):
    policy=PaperSessionPolicy()
    p=position[1] | {
        "asset_class":"OPCIONES","settlement":"INMEDIATA",
        "features_json":json.dumps({"financial_contract":{"expires_at":"2026-10-16T15:30:00"}}),
    }
    assert policy.execution_error(p,"2026-10-16T14:00:00-03:00") == "OPTION_EXPIRY_UNAVAILABLE"


def test_supervisor_silencioso_o_posicion_pendiente_bloquea_nuevas_compras(position):
    broker,p,q = position
    assert admission_error(broker.store,q.observed_at) == "EXIT_SUPERVISOR_UNAVAILABLE"
    sup = PositionExitSupervisor(broker,clock_fn=lambda:q.observed_at)
    sup.tick({key(p):q})
    assert admission_error(broker.store,q.observed_at) == "EXIT_READER_UNAVAILABLE"
    with broker.store.connect() as c:
        c.execute("INSERT INTO paper_exit_reader_state VALUES(1,?,'READY','fixture')",(q.observed_at,))
    assert admission_error(broker.store,q.observed_at) == ""
    assert admission_error(broker.store,"2026-08-28T11:00:21-03:00") == "EXIT_SUPERVISOR_STALE"
    sup.tick({})
    assert admission_error(broker.store,q.observed_at) == "OPEN_POSITION_NEEDS_SUPERVISION_OR_EXIT"


def test_iol_exit_coverage_is_bound_to_its_portfolio_gateway_and_book_clock(position, monkeypatch):
    from bs_instrument_contracts import aware_datetime, utc_microseconds
    import bm_exit_supervisor as exit_guard

    broker, p, q = position
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: q.observed_at)
    supervisor.tick({key(p): q})
    monkeypatch.setattr(exit_guard, "iol_exit_proof_required", lambda: True)
    monkeypatch.setattr(exit_guard, "iol_exit_socket_digest", lambda store: "a" * 64)
    scope = exit_guard.exit_scope_digest([p])
    expiry = utc_microseconds(q.observed_at) + 5_000_000
    with broker.store.connect() as connection:
        connection.execute("INSERT INTO paper_exit_reader_state VALUES(1,?,'READY',?)",
                           (q.observed_at, f"iol_exit_proof={scope}:{'a' * 64}:{expiry}"))
    assert not admission_error(broker.store, q.observed_at)
    assert admission_error(broker.store, aware_datetime(q.observed_at) + timedelta(seconds=6)) == "EXIT_READER_COVERAGE_EXPIRED"
    with monkeypatch.context() as changed:
        changed.setattr(exit_guard, "iol_exit_socket_digest", lambda store: "b" * 64)
        assert admission_error(broker.store, q.observed_at) == "EXIT_READER_GATEWAY_CHANGED"
    with broker.store.connect() as connection:
        connection.execute("UPDATE paper_positions SET settlement='INMEDIATA' WHERE paper_id=?", (p["paper_id"],))
    assert admission_error(broker.store, q.observed_at) == "EXIT_READER_PORTFOLIO_CHANGED"


def _fixture_iol_exit_reader(q, calls, *, error=None):
    """Mock just the IPC boundary; no wire, owner socket or real provider.

    Exercise the real IOL reader and normalizer. The in-memory capture does
    not append authenticated gateway receipts or grant entry authority.
    """
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from bs_instrument_contracts import aware_datetime

    received = (aware_datetime(q.observed_at) + timedelta(seconds=1)).isoformat()

    class FixtureClient:
        def market_read(self, endpoint, identity, *, consumer, priority, read_receipts=None):
            calls.append((endpoint, identity, consumer, priority))
            assert identity == ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
            assert (consumer, priority) == ("exit_reader", "EXIT_CRITICAL")
            assert read_receipts is not None
            if error is not None:
                raise error
            base = {"symbol": "GGAL", "market": "BCBA", "settlement_term": "T1"}
            if endpoint == "asset":
                return {**base, "currency": "ARS", "asset_type": "ACCIONES"}, received
            assert endpoint == "depth", "EXIT must not read a last-trade quote"
            return {**base, "last_updated": q.book_at,
                    "bids": [{"price": 99, "size": 1000}],
                    "asks": [{"price": 101, "size": 1000}]}, received

    return IOLGatewayMarketReader(FixtureClient(), consumer="exit_reader",
                                 clock=lambda: aware_datetime(received)), received


def test_lector_salidas_solo_pide_book_y_guarda_fecha_fuente(position,monkeypatch):
    from bs_instrument_contracts import aware_datetime

    broker,p,q = position
    calls = []
    reader, received = _fixture_iol_exit_reader(q, calls)
    assert collect_exit_books(reader,broker.store,PaperSessionPolicy(),received) == 0
    assert [c[0] for c in calls] == ["asset", "depth"]
    saved = broker.store.latest_quote(p)
    assert aware_datetime(saved.book_at) == aware_datetime(q.book_at)
    assert aware_datetime(saved.observed_at) == aware_datetime(received)
    assert aware_datetime(saved.book_at) < aware_datetime(saved.observed_at)
    assert saved.last_kind == "REFERENCE" and saved.trade_at is None
    assert saved.metadata_source == "IOL_REST"
    assert saved.opening_block_reason == "IOL_EXIT_OBSERVATION_ONLY"


def test_reloj_avanza_mientras_cuatro_procesos_hijos_estan_bloqueados(position,monkeypatch):
    broker,p,_ = position
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES","180")
    command = [sys.executable,"-c","import time; time.sleep(60)"]
    children = ChildProcesses({"scanner":command,"reader":command,"notifications":command,"candles":command}, startup_grace_seconds=0)
    stop = threading.Event()
    thread = threading.Thread(target=run_clock,args=(broker.store,children,stop),
        kwargs={"clock_fn":lambda:"2026-08-28T14:01:00-03:00","interval":0.02})
    thread.start()
    try:
        deadline = time.monotonic()+5
        while time.monotonic()<deadline:
            with broker.store.connect() as c:
                result = c.execute("SELECT state FROM paper_exit_intents").fetchone()
            if result:
                break
            time.sleep(.02)
        assert result[0] == "EXIT_PENDING_NO_QUOTE"
        assert len(children.processes) == 4
        assert all(p.poll() is None for p in children.processes.values())
    finally:
        stop.set()
        thread.join(timeout=12)
    assert not thread.is_alive()
    assert all(p.poll() is not None for p in children.processes.values())


def test_exit_reader_health_write_does_not_die_on_sqlite_contention(tmp_path):
    store = PaperStore(str(tmp_path / "locked.db"))
    blocker = sqlite3.connect(store.path, timeout=1)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        assert _reader_status_write(store, "READY", "fixture") is False
        assert _best_effort_runtime_event(store, "EXIT_TEST", "locked") is False
    finally:
        blocker.rollback()
        blocker.close()
    assert _reader_status_write(store, "READY", "recovered") is True
    with store.connect() as connection:
        row = connection.execute("select state,detail from paper_exit_reader_state where id=1").fetchone()
    assert tuple(row) == ("READY", "recovered")


def test_exit_clock_survives_contended_tick_and_health_then_recovers(monkeypatch):
    import bv_paper_runtime as runtime

    calls = []
    class Supervisor:
        def __init__(self, *_args, **_kwargs):
            pass
        def tick(self):
            calls.append("tick")
            if calls.count("tick") == 1:
                raise sqlite3.OperationalError("database is locked")
            self.heartbeat("recovered", "RUNNING", "supervised")
        def heartbeat(self, _at, state, _detail):
            calls.append(state)
            if state == "DEGRADED":
                raise sqlite3.OperationalError("database is locked")
    class Broker:
        session_policy = None
        def supervise_futures(self, _at):
            calls.append("supervise")
        def mark_equity(self, *_args, **_kwargs):
            calls.append("mark")
    class Children:
        def poll(self):
            calls.append("poll")
        def close(self):
            calls.append("close")
    class Stop:
        count = 0
        def is_set(self):
            return self.count >= 2
        def wait(self, _seconds):
            self.count += 1
    monkeypatch.setattr(runtime, "PositionExitSupervisor", Supervisor)
    monkeypatch.setattr(runtime, "broker_from_environment", lambda *_a, **_kw: Broker())
    monkeypatch.setattr(runtime, "publish_child_health", lambda *_a, **_kw: None)
    from types import SimpleNamespace
    run_clock(SimpleNamespace(path=":memory:"), Children(), Stop(),
              clock_fn=lambda: "2026-10-14T14:00:00Z", interval=0)
    assert calls.count("tick") == 2
    assert "DEGRADED" in calls and "RUNNING" in calls and "supervise" in calls
    assert calls[-2:] == ["STOPPED", "close"]


def test_exit_heartbeat_only_suppresses_sqlite_contention():
    class Supervisor:
        def heartbeat(self, *_args):
            raise sqlite3.OperationalError("no such table: paper_supervisor_state")
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        _best_effort_supervisor_heartbeat(Supervisor(), "now", "DEGRADED", "fixture")


def test_exit_book_error_records_stage_and_sqlite_code(position, monkeypatch):
    broker,p,q = position
    calls = []
    reader, received = _fixture_iol_exit_reader(q, calls)
    events=[]
    # Python's manually constructed OperationalError lacks SQLite's code.
    # Use the explicit equivalent of SQLITE_BUSY to exercise the audit suffix.
    error = sqlite3.OperationalError("database is locked")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    error.sqlite_errorname = "SQLITE_BUSY"
    def write_blocked(*_args, **_kwargs):
        raise error
    monkeypatch.setattr(broker.store, "add_quote", write_blocked)
    monkeypatch.setattr(
        broker.store, "event",
        lambda event_type,detail,paper_id=None: events.append((event_type,detail,paper_id)))

    assert collect_exit_books(reader,broker.store,PaperSessionPolicy(),received) == 1
    assert [c[0] for c in calls] == ["asset", "depth"]
    assert len(events) == 1
    assert events[0][0] == "EXIT_BOOK_ERROR"
    assert "stage=PERSIST_QUOTE" in events[0][1]
    assert "OperationalError" in events[0][1]
    assert "sqlite=SQLITE_BUSY" in events[0][1]
    assert events[0][2] == p["paper_id"]


def test_run_reader_source_has_explicit_sqlite_contention_recovery():
    import inspect
    import bv_paper_runtime as runtime
    source=inspect.getsource(runtime.run_reader)
    assert "except sqlite3.OperationalError as exc" in source
    assert "_sqlite_contention(exc)" in source
    assert "SQLite contention; reintento acotado" in source


@pytest.mark.parametrize("code,status,reattach", [
    ("IOL_REST_HTTP_ERROR", 401, True),
    ("IOL_GATEWAY_OWNER_CHANGED", None, True),
    ("IOL_REST_HTTP_ERROR", 429, False),
])
def test_exit_book_gateway_auth_reaches_reattach_and_429_counts_once(position, code, status, reattach, monkeypatch):
    from iol_rest_readonly_rc6 import IOLRestError

    broker, held, q = position
    calls, events = [], []
    error = IOLRestError(code, status_code=status)
    reader, received = _fixture_iol_exit_reader(q, calls, error=error)
    monkeypatch.setattr(broker.store, "event",
        lambda event_type,detail,paper_id=None: events.append((event_type,detail,paper_id)))
    if reattach:
        with pytest.raises(IOLRestError, match=code) as caught:
            collect_exit_books(reader, broker.store, PaperSessionPolicy(), received)
        assert caught.value is error and not events
    else:
        assert collect_exit_books(reader, broker.store, PaperSessionPolicy(), received) == 1
        assert len(events) == 1 and events[0][0] == "EXIT_BOOK_ERROR"
        assert "stage=BROKER_BOOK" in events[0][1] and f"iol_reason={code}" in events[0][1]
        assert events[0][2] == held["paper_id"]
    assert [c[0] for c in calls] == ["asset"]


@pytest.mark.parametrize('locked_risk_ok', [True, False])
def test_risk_projection_failure_blocks_new_entry_before_independent_exit(position, monkeypatch, locked_risk_ok):
    broker, held, opening = position
    broker.store.add_quote(opening)
    clock = [opening.observed_at]
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: clock[0])
    supervisor.tick({key(held): opening})
    with broker.store.connect() as db:
        db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,'READY','fixture')", (clock[0],))
        assert db.execute("SELECT state FROM paper_daily_risk WHERE currency='ARS'").fetchone()[0] == 'READY'
    assert admission_error(broker.store, clock[0]) == ''
    original_risk = broker.daily_risk.evaluate
    def risk(at, *, connection=None, **kwargs):
        if connection is None or not locked_risk_ok:
            raise sqlite3.OperationalError('synthetic risk projection failure')
        return original_risk(at, connection=connection, **kwargs)
    monkeypatch.setattr(broker.daily_risk, 'evaluate', risk)
    clock[0] = '2026-08-28T11:00:05-03:00'
    exit_quote = quote(price='90', at=clock[0])
    broker.store.add_quote(exit_quote)
    assert admission_error(broker.store, clock[0]) == ''  # prior health still current
    checked = []
    def close(held_position, q, cause, *, as_of):
        # The previous READY risk row must not authorize concurrent entries.
        # DEGRADED must be durable *before* the independent exit is attempted.
        assert admission_error(broker.store, as_of) == 'EXIT_SUPERVISOR_UNAVAILABLE'
        checked.append(cause)
        return broker._close(held_position, q, cause, as_of=as_of)
    supervisor.close_fn = close
    verdict, = supervisor.tick({key(held): exit_quote})
    assert checked == ['STOP_PAPER']
    assert verdict.state == ('CLOSED' if locked_risk_ok else 'EXIT_PENDING_EXECUTION')
    assert admission_error(broker.store, clock[0]) == 'EXIT_SUPERVISOR_UNAVAILABLE'
    with broker.store.connect() as db:
        health = db.execute('SELECT state,detail FROM paper_supervisor_state').fetchone()
        assert health[0] == 'DEGRADED' and 'DAILY_RISK_EVALUATION_BLOCKED' in health[1]
        assert 'synthetic risk projection failure' not in health[1]
        assert db.execute("SELECT COUNT(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == int(locked_risk_ok)
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


@pytest.mark.parametrize('fault', [ValueError, sqlite3.OperationalError])
def test_settlement_failure_publishes_degraded_before_supervising_valid_spot(position, monkeypatch, fault):
    broker, held, opening = position
    broker.store.add_quote(opening)
    clock = [opening.observed_at]
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: clock[0])
    supervisor.tick({key(held): opening})
    with broker.store.connect() as db:
        db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,'READY','fixture')", (clock[0],))
        prior_cash_events = db.execute("SELECT COUNT(*) FROM paper_cauciones").fetchone()[0]
    assert admission_error(broker.store, clock[0]) == ''
    def reject(_at):
        raise fault('synthetic settlement failure')
    monkeypatch.setattr(broker, 'settle_cauciones', reject)
    clock[0] = '2026-08-28T11:00:05-03:00'
    exit_quote = quote(price='90', at=clock[0])
    broker.store.add_quote(exit_quote)
    assert admission_error(broker.store, clock[0]) == ''  # prior health still current
    checked = []
    def close(held_position, q, cause, *, as_of):
        assert admission_error(broker.store, as_of) == 'EXIT_SUPERVISOR_UNAVAILABLE'
        checked.append(cause)
        return broker._close(held_position, q, cause, as_of=as_of)
    supervisor.close_fn = close
    verdict, = supervisor.tick({key(held): exit_quote})
    assert checked == ['STOP_PAPER'] and verdict.state == 'CLOSED'
    assert admission_error(broker.store, clock[0]) == 'EXIT_SUPERVISOR_UNAVAILABLE'
    with broker.store.connect() as db:
        state, detail = db.execute('SELECT state,detail FROM paper_supervisor_state').fetchone()
        assert state == 'DEGRADED' and 'CAUCION_SETTLEMENT_BLOCKED' in detail
        assert 'synthetic settlement failure' not in detail
        assert db.execute("SELECT COUNT(*) FROM paper_cauciones").fetchone()[0] == prior_cash_events
        assert db.execute("SELECT COUNT(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == 1
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


def test_supervisor_risk_error_keeps_heartbeat_write_failure_failclosed(position, monkeypatch):
    broker, held, opening = position
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: opening.observed_at)
    def risk(*_args, **_kwargs):
        raise ValueError('synthetic risk projection error')
    def heartbeat(*_args, **_kwargs):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(broker.daily_risk, 'evaluate', risk)
    monkeypatch.setattr(supervisor, 'heartbeat', heartbeat)
    monkeypatch.setattr(broker.store, 'exit_positions', lambda: pytest.fail('cannot attest degraded heartbeat'))
    with pytest.raises(sqlite3.OperationalError, match='database is locked'):
        supervisor.tick({key(held): opening})


def test_supervisor_runtime_contexts_close_before_return(position, monkeypatch):
    broker, held, opening = position
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: opening.observed_at)
    original, handles = broker.store.connect, []
    def connect():
        db = original()
        handles.append(db)
        return db
    monkeypatch.setattr(broker.store, 'connect', connect)
    supervisor.heartbeat(opening.observed_at)
    assert supervisor.supervise(held, opening, opening.observed_at).state == 'OPEN'
    assert len(handles) >= 3
    for db in handles:
        with pytest.raises(sqlite3.ProgrammingError, match='closed'):
            db.execute('SELECT 1')
