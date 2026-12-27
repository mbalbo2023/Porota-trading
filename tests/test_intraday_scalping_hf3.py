"""Contratos offline del scanner intradiario HF3."""
from datetime import datetime, timedelta
import json
from json import JSONDecodeError

import pytest
from tests.rc6_convergence_fixtures import with_synthetic_volume_contract

from be_paper_engine import PaperStore
import bg_paper_dashboard as dashboard
import cf_intraday_scalping as scalping
import bu_instrument_catalog as catalog
import bd_ppi_readonly_guard as readonly


START = datetime.fromisoformat("2026-09-01T10:30:00-03:00")


def payload(count, *, changed=None):
    result = []
    for index in range(count):
        price = 100 + index / 10
        volume = 20 if index % 2 == 0 else 10
        if changed is not None and index == changed:
            volume += 1
        result.append({"date": (START + timedelta(minutes=index)).isoformat(),
                       "price": price, "volume": volume})
    return result


def record(**changes):
    return with_synthetic_volume_contract(dict(ticker="GGAL",instrument_type="ACCIONES",market="BYMA",
                currency="ARS",settlement="A-24HS",capability="READY_PAPER_SPOT",
                status="AVAILABLE") | changes)


@pytest.fixture
def store(tmp_path):
    value = PaperStore(str(tmp_path / "paper.db"))
    catalog.init_schema(value)
    scalping.init_schema(value)
    return value


def test_payload_observado_es_minuto_precio_volumen_sin_inventar_ohlc():
    points = scalping.normalize_payload(payload(10),
        received_at="2026-09-01T10:40:00-03:00")
    assert len(points) == 10
    assert points[0][1:] == (scalping.Decimal("100.0"), scalping.Decimal("20"))
    assert points[-1][0].endswith("+00:00")


def test_volumen_se_confirma_solo_con_solapamiento_estable_y_minuto_nuevo(store):
    first = scalping.normalize_payload(payload(10),received_at="2026-09-01T10:40:00-03:00")
    result1 = scalping.persist_payload(store,record(),first,
                                       received_at="2026-09-01T10:40:00-03:00")
    assert result1["state"] == "PENDING_LIVE_CONFIRMATION"
    second = scalping.normalize_payload(payload(11),received_at="2026-09-01T10:41:00-03:00")
    result2 = scalping.persist_payload(store,record(),second,
                                       received_at="2026-09-01T10:41:00-03:00")
    assert result2["state"] == "CONFIRMED_INTERVAL_VOLUME"
    with store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM ppi_intraday_points").fetchone()[0] == 11


def test_revision_del_volumen_cerrado_preserva_la_confirmacion_del_precio(store):
    first = scalping.normalize_payload(payload(10),received_at="2026-09-01T10:40:00-03:00")
    scalping.persist_payload(store,record(),first,received_at="2026-09-01T10:40:00-03:00")
    changed = scalping.normalize_payload(payload(11,changed=0),received_at="2026-09-01T10:41:00-03:00")
    result = scalping.persist_payload(store,record(),changed,
                                      received_at="2026-09-01T10:41:00-03:00")
    assert result["state"] == "CONFIRMED_PRICE_EVENTS"
    assert result["changed"] == 0
    with store.connect() as connection:
        detail = json.loads(connection.execute("SELECT detail FROM ppi_intraday_contract_state").fetchone()[0])
    assert detail["volume_contract_state"] == "PPI_CLOSED_VOLUME_REVISED"


def _catalog_batch(store, rows):
    with store.connect() as connection:
        connection.execute("""CREATE TABLE IF NOT EXISTS candidate_identity_v2(
          ticker TEXT NOT NULL,instrument_type TEXT NOT NULL,market TEXT NOT NULL,
          currency TEXT NOT NULL,settlement TEXT NOT NULL,can_simulate INTEGER NOT NULL,
          status TEXT NOT NULL,detail TEXT NOT NULL,checked_at TEXT NOT NULL,
          PRIMARY KEY(ticker,instrument_type,market,currency,settlement))""")
        for row in rows:
            connection.execute("""INSERT INTO financial_instrument_catalog VALUES(
              ?,?,?,?,?,'PPI_FIELD','test',?,'run','AVAILABLE',?,?)""",
              (row["ticker"],row["instrument_type"],row["market"],row["currency"],row["settlement"],
               "2026-09-01T10:00:00-03:00",row["capability"],json.dumps(row)))
        connection.executemany("""INSERT INTO candidate_identity_v2 VALUES(
          ?,?,?,?,?,?,?,?,?)""", [
            (row["ticker"],row["instrument_type"],row["market"],row["currency"],
             row["settlement"],int(row["capability"].startswith("READY_PAPER_")),
             "AVAILABLE" if row["capability"].startswith("READY_PAPER_") else "PAUSED_EXPLICIT",
             row["capability"],"2026-09-01T10:00:00-03:00")
            for row in rows])


def test_rotacion_usa_solo_spot_ready_y_excluye_derivados(store):
    _catalog_batch(store, [
        record(),
        record(ticker="AAPLD",instrument_type="CEDEARS",currency="USD_MEP"),
        record(ticker="DLR/NOV26",instrument_type="FUTUROS",market="ROFEX",
               currency="USD",settlement="INMEDIATA",capability="NEEDS_FUTURES_MARGIN_AND_CONTRACT"),
    ])
    selected, _, total = scalping.select_batch(store,limit=8)
    assert total == 2
    assert {row["market"] for row in selected} == {"BYMA"}
    assert {row["instrument_type"] for row in selected} == {"ACCIONES","CEDEARS"}


def test_minimum_batch_rotates_beyond_all_eight_focus_symbols(store):
    _catalog_batch(store, [record(ticker=ticker) for ticker in (*scalping.FOCUS, "LOMA", "TECO2")])
    cursor = 0
    seen = set()
    for _ in range(3):
        selected, cursor, total = scalping.select_batch(store, limit=8, cursor=cursor)
        assert total == 10 and len(selected) == 8
        seen.update(row["ticker"] for row in selected)
    assert seen == set(scalping.FOCUS) | {"LOMA", "TECO2"}


def test_dashboard_tiene_solapa_y_declara_scanner_sin_fills(monkeypatch, store):
    monkeypatch.setattr(dashboard,"DB_PATH",store.path)
    body = dashboard.scalping_page()
    assert "href='/scalping'>Scalping</a>" in body
    assert "ACTIVE_OBSERVE" in body
    assert "no genera fills" in body
    assert "Órdenes reales" in body
    assert "Economía matemática REPORT_ONLY" in dashboard.health_page()


def test_configuracion_rc6_es_report_only_y_reduce_riesgo(monkeypatch, store):
    from bv_paper_runtime import broker_from_environment
    monkeypatch.delenv("PAPER_ECONOMIC_GATE_MODE",raising=False)
    monkeypatch.delenv("PAPER_RISK_PER_TRADE",raising=False)
    monkeypatch.delenv("PAPER_MAX_OPEN_POSITIONS",raising=False)
    broker = broker_from_environment(store)
    assert broker.economics_mode == "REPORT_ONLY"
    assert broker.risk_pct == scalping.Decimal("0.002")
    assert broker.max_positions == 5
    import porota_mode_manager as mode
    settings = mode.paper_settings({"PAPER_ECONOMIC_GATE_MODE":"SHADOW",
                                    "PAPER_RISK_PER_TRADE":"0.5"})
    assert settings["PAPER_ECONOMIC_GATE_MODE"] == "REPORT_ONLY"
    assert settings["PAPER_RISK_PER_TRADE"] == "0.002"


def test_salud_binding_es_roja_si_una_falla_economica_igual_abrio(monkeypatch, store):
    import bf_production_paper_observer as observer
    monkeypatch.setenv("PAPER_ECONOMIC_GATE_MODE","BINDING")
    observer._support_schema(store)
    with store.connect() as connection:
        connection.execute("""INSERT INTO trade_gate_evaluations
          (evaluated_at,decision_key,symbol,technical_gate,ai_gate,
           patrimonial_gate,final_result,reason,paper_id,detail_json)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",
          (scalping._stamp(datetime.now().astimezone()),"hf3","GGAL","APPROVE","NOT_USED",
           "APPROVE","OPENED_SIMULATED","test",None,
           json.dumps({"economics":{"passed":False}})))
    observer._publish_economic_report_health(store)
    with store.connect() as connection:
        row=connection.execute("SELECT state,detail FROM api_health WHERE component='PAPER_ECONOMIC_GATE_REPORT'").fetchone()
    assert row["state"] == "ROJO"
    assert "BINDING bloquea" in row["detail"]


def test_instrument_not_found_is_explicit_strategy_unavailability():
    error = Exception("Instrument not found")
    assert readonly.instrument_not_found(error) is True
    assert readonly.classify_read_error(error) == "PPI_INSTRUMENT_NOT_FOUND"
    assert readonly.transient_payload_error(error) is False


def test_worker_does_not_degrade_for_explicit_ppi_instrument_unavailable(monkeypatch, store):
    import rc6_ppi_gateway_reader_adapter as gateway

    class FakeStop:
        stopped = False
        def is_set(self):
            return self.stopped
        def wait(self, seconds):
            if seconds >= 60:
                self.stopped = True

    class FakeReader:
        metrics = {"http_blocked": 12}  # Prior/other-role denials do not block this batch.
        def __init__(self, *args, **kwargs):
            pass
        def login_once(self):
            raise AssertionError("SCALPING_CHILD_SECOND_SDK_LOGIN_FORBIDDEN")
        def intraday(self, ticker, instrument_type, settlement):
            if ticker == "BAES":
                raise Exception("Instrument not found")
            return []
        def close(self):
            pass

    events = []
    native_event = store.event
    def capture_event(*args):
        events.append(args)
        native_event(*args)
    monkeypatch.setattr(store, "event", capture_event)
    heartbeats = []
    selected = [
        record(ticker="BAES"),
        record(ticker="GGAL"),
    ]
    monkeypatch.setattr(scalping, "_market_open", lambda at: True)
    monkeypatch.setattr(scalping, "select_batch",
                        lambda store, limit, cursor=0: (selected, 2, len(selected)))
    monkeypatch.setattr(scalping, "normalize_payload", lambda payload, received_at: [])
    monkeypatch.setattr(scalping, "persist_payload",
                        lambda store, record, points, received_at: {"inserted": 0, "state": "PENDING_LIVE_CONFIRMATION"})
    monkeypatch.setattr(scalping, "evaluate_candidate", lambda store, record, at: "HOLD")
    monkeypatch.setattr(scalping, "_heartbeat",
                        lambda store, **kwargs: heartbeats.append(kwargs))
    attached = []
    def fake_gateway_connect(database, *, consumer):
        assert database == store.path and consumer == "scalping"
        attached.append(consumer)
        return FakeReader()
    monkeypatch.setattr(gateway, "connect_paper_gateway_reader", fake_gateway_connect)
    monkeypatch.setenv("PAPER_INTRADAY_SCAN_SECONDS", "60")

    scalping.run_worker(store, FakeStop(), clock_fn=lambda: START)
    assert attached == ["scalping"]

    running = [row for row in heartbeats if row["state"] == "RUNNING"]
    assert running and running[0]["successful"] == 1 and running[0]["failed"] == 0
    assert "intraday_unavailable=1" in running[0]["detail"]
    assert any(event[0] == "INTRADAY_SCALPING_UNSUPPORTED" for event in events)
    assert not any(event[0] == "INTRADAY_SCALPING_ERROR" for event in events)


def test_worker_retries_same_rotation_after_confirmed_backoff(monkeypatch, store):
    import rc6_ppi_gateway_reader_adapter as gateway

    monotonic = [0.0]
    requests = []
    beats = []

    class Stop:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            monotonic[0] += seconds
            if seconds >= 60:
                self.stopped = True

    class Reader:
        metrics = {"native_backoff_remaining_seconds": 69, "http_blocked": 12}
        last_read_error_code = None

        def intraday(self, ticker, *_):
            requests.append((ticker, monotonic[0]))
            if len(requests) == 1:
                self.last_read_error_code = "PPI_NATIVE_HTTP_429"
                raise gateway.SharedFeedUnavailable(self.last_read_error_code)
            self.last_read_error_code = None
            return []

        def close(self):
            pass

    monkeypatch.setattr(scalping.time, "monotonic", lambda: monotonic[0])
    monkeypatch.setattr(gateway, "connect_paper_gateway_reader", lambda *_a, **_kw: Reader())
    monkeypatch.setattr(scalping, "_market_open", lambda *_: True)
    monkeypatch.setattr(scalping, "_heartbeat", lambda _store, **data: beats.append(data))
    monkeypatch.setattr(scalping, "select_batch", lambda *_a, **_kw: ([record(), record(ticker="PAMP")], 2, 2))
    monkeypatch.setattr(scalping, "normalize_payload", lambda *_a, **_kw: [])
    monkeypatch.setattr(scalping, "persist_payload", lambda *_a, **_kw: {"inserted": 0, "state": "PENDING_LIVE_CONFIRMATION"})
    monkeypatch.setattr(scalping, "evaluate_candidate", lambda *_a, **_kw: "HOLD")
    monkeypatch.setenv("PAPER_INTRADAY_SCAN_SECONDS", "180")
    scalping.run_worker(store, Stop(), clock_fn=lambda: START)

    assert requests[0] == (requests[1][0], 0) and requests[1][1] == 69
    assert requests[2][0] == "PAMP"
    assert [beat["state"] for beat in beats].count("PROVIDER_BACKOFF") >= 2
    assert any(beat["state"] == "RUNNING" and beat["successful"] == 2 for beat in beats)


def test_lectura_vacia_se_reintenta_una_sola_vez_sin_login():
    calls=[]
    def read():
        calls.append(1)
        if len(calls) == 1:
            raise JSONDecodeError("Expecting value", "", 0)
        return {"book":"ok"}
    pauses=[]
    assert readonly.retry_read(read,pause=pauses.append) == {"book":"ok"}
    assert len(calls) == 2 and pauses == [0.35]


def test_unauthorized_invalida_sesion_y_no_se_reintenta():
    calls=[]
    def read():
        calls.append(1)
        raise Exception("Unauthorized")
    with pytest.raises(Exception,match="Unauthorized"):
        readonly.retry_read(read,pause=lambda _:None)
    assert len(calls) == 1
    assert readonly.session_invalid(Exception("Unauthorized")) is True
