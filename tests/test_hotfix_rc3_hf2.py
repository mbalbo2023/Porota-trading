"""Contratos defensivos del hotfix RC3-HF2."""

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import be_paper_engine as engine
import bf_production_paper_observer as observer
import bg_paper_dashboard as dashboard


def quote(symbol="GGAL", price="100", minute=0):
    at = (datetime.now(timezone.utc) + timedelta(minutes=minute)).isoformat()
    value = Decimal(price)
    return engine.Quote(
        symbol, "ACCIONES", "A-24HS", value, value - Decimal("0.10"),
        value + Decimal("0.10"), Decimal("1000"), Decimal("1000"), at,
        currency="ARS", market="BYMA", metadata_source="TEST",
        book_at=at, trade_at=at, last_kind="TRADE",
    )


def add_focus_catalog(store, identities, *, capability="READY_PAPER_SPOT"):
    with store.connect() as connection:
        for ticker, kind, settlement in identities:
            connection.execute("""INSERT INTO financial_instrument_catalog VALUES(
              ?,?,'BYMA','ARS',?,'PPI_FIELD','test',?,'run','AVAILABLE',?,?)""",
              (ticker, kind, settlement, engine.now_iso(), capability,
               json.dumps({"ticker": ticker, "instrumentType": kind,
                           "market": "BYMA", "currency": "ARS",
                           "settlement": settlement})))


def test_focus_8_de_8_verde_y_habilita_aperturas(tmp_path):
    store = engine.PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    add_focus_catalog(store, observer.FOCUS_SYMBOLS)
    result = observer._focus_coverage(store)
    assert result["state"] == "VERDE"
    assert result["matched_count"] == 8
    assert result["allow_new_openings"] is True


def test_focus_identidad_distinta_no_se_acepta_silenciosamente(tmp_path):
    store = engine.PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    add_focus_catalog(store, [("GGAL", "ACCIONES", "INMEDIATA")])
    result = observer._focus_coverage(store)
    assert result["state"] == "ROJO"
    assert result["matched_count"] == 0
    assert result["allow_new_openings"] is False
    assert result["missing"][0]["reason"].startswith("IDENTIDAD_DISTINTA")


def test_bloqueo_de_aperturas_no_impide_cerrar_posicion(tmp_path):
    store = engine.PaperStore(str(tmp_path / "paper.db"))
    broker = engine.PaperBroker(store, initial_cash="100000")
    opened, _, _ = broker._open(quote(), Decimal("0.9"), {})
    assert opened
    position = store.open_positions()[0]
    closing = replace(quote(price=str(Decimal(position["target_price"]) + 2), minute=1),
                      bid=Decimal(position["target_price"]) + 1,
                      ask=Decimal(position["target_price"]) + 2)
    broker.on_quote(closing, allow_new_openings=False,
                    opening_block_reason="Cobertura 0/8")
    assert store.open_positions() == []
    assert store.recent_closed(1)[0]["close_reason"] == "TAKE_PROFIT_PAPER"


def test_factibilidad_separa_foco_de_rotacion(monkeypatch):
    monkeypatch.setattr(observer, "INTERVAL", 60)
    monkeypatch.setattr(observer, "PPI_CALL_BUDGET_SECONDS", 2)
    monkeypatch.setattr(observer, "SIGNAL_MIN_SAMPLES", 6)
    monkeypatch.setattr(observer, "SIGNAL_WINDOW_MINUTES", 90)
    result = observer._sampling_feasibility(
        20, eligible_total=200, focus_count=8, open_count=0
    )
    assert result["focus_feasible"] is True
    assert result["rotation_feasible"] is False
    assert result["focus_estimated_samples_per_window"] >= 6
    assert result["rotation_estimated_samples_per_window"] < 6


def test_economia_report_only_cuenta_apertura_con_fallo(tmp_path):
    store = engine.PaperStore(str(tmp_path / "paper.db"))
    with store.connect() as connection:
        connection.execute("""INSERT INTO trade_gate_evaluations
          (evaluated_at,decision_key,symbol,technical_gate,ai_gate,
           patrimonial_gate,final_result,reason,paper_id,detail_json)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",
          (engine.now_iso(), "key", "GGAL", "APPROVE", "NOT_USED", "APPROVE",
           "OPENED_SIMULATED", "test", "PAPER-test",
           json.dumps({"economics": {"passed": False}})))
    result = observer._economic_report_summary(store)
    assert result == {"evaluated": 1, "passed": 0, "failed": 1,
                      "opened_with_failure": 1, "blocked_with_failure": 0, "unknown_mode_opened_with_failure": 1}


def test_ingesta_background_se_limita_a_una_vez_por_rueda_postcierre(tmp_path):
    store = engine.PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    first_attempt = datetime(2026, 9, 28, 17, 5, tzinfo=observer.TZ)
    with store.connect() as connection:
        connection.execute("INSERT INTO source_sync VALUES(?,?,?,?,?,?)",
                           ("PPI_PRODUCTION_HISTORY", "ROJO", first_attempt.isoformat(),
                            None, 0, "falló"))
    assert observer._background_ingest_due(
        store, now=datetime(2026, 9, 28, 23, 30, tzinfo=observer.TZ)
    ) is False
    assert observer._background_ingest_due(
        store, now=datetime(2026, 9, 29, 16, 59, tzinfo=observer.TZ)
    ) is False
    assert observer._background_ingest_due(
        store, now=datetime(2026, 9, 29, 17, 1, tzinfo=observer.TZ)
    ) is False
    assert observer._background_ingest_due(
        store, now=datetime(2026, 9, 29, 17, 14, tzinfo=observer.TZ)
    ) is False
    # En septiembre, el piso EOD es 17:15 ART; cierre spot 17:00 no basta.
    assert observer._background_ingest_due(
        store, now=datetime(2026, 9, 29, 17, 15, tzinfo=observer.TZ)
    ) is True


def test_ingesta_background_bloqueada_o_fallida_no_reintenta_cada_poll(
        tmp_path, monkeypatch):
    due = observer._background_ingest_due
    stamp = "2026-09-29T20:05:00+00:00"  # 17:05 ART
    monkeypatch.setattr(observer, "now_iso", lambda: stamp)
    monkeypatch.setattr(observer, "_background_ingest_due", lambda _store: True)
    for failure in (False, True):
        store = engine.PaperStore(str(tmp_path / f"paper_{failure}.db"))
        observer._support_schema(store)
        with store.connect() as connection:
            connection.execute("INSERT INTO source_sync VALUES(?,?,?,?,?,?)",
                               ("PPI_PRODUCTION_HISTORY", "AMARILLO",
                                "2026-09-25T20:00:00+00:00", None, 0,
                                "history migration deferred"))
        if failure:
            def blocked(_reader, _store, *, session_only):
                assert session_only
                raise RuntimeError("HISTORY_COPY_MIGRATION_REQUIRED")
            monkeypatch.setattr(observer, "_download_histories", blocked)
        else:
            monkeypatch.setattr(observer, "_download_histories", lambda *_, session_only: 0)
        assert observer._background_ingest(None, store) == (None if failure else 0)
        with store.connect() as connection:
            checked = connection.execute("""SELECT checked_at FROM api_health
                WHERE component='PPI_BACKGROUND_INGEST'""").fetchone()[0]
            source = connection.execute("""SELECT last_attempt_at FROM source_sync
                WHERE source='PPI_PRODUCTION_HISTORY'""").fetchone()[0]
        assert checked == stamp
        assert source == "2026-09-25T20:00:00+00:00"
        assert due(store, now=datetime(2026, 9, 29, 23, 30, tzinfo=observer.TZ)) is False
        assert due(store, now=datetime(2026, 9, 30, 16, 59, tzinfo=observer.TZ)) is False
        assert due(store, now=datetime(2026, 9, 30, 17, 1, tzinfo=observer.TZ)) is False
        assert due(store, now=datetime(2026, 9, 30, 17, 14, tzinfo=observer.TZ)) is False
        assert due(store, now=datetime(2026, 9, 30, 17, 15, tzinfo=observer.TZ)) is True


def test_ingesta_background_usa_history_y_nunca_current_book(tmp_path, monkeypatch):
    store = engine.PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    calls = []

    class Reader:
        def current(self, *_args):
            raise AssertionError("current no debe usarse fuera de rueda")

        def book(self, *_args):
            raise AssertionError("book no debe usarse fuera de rueda")

    reader = Reader()
    monkeypatch.setattr(
        observer,
        "_download_histories",
        lambda received, received_store, *, session_only: (
            calls.append(("history", received, received_store, session_only)) or 1
        ),
    )
    monkeypatch.setattr(observer, "_background_ingest_due", lambda _store: False)
    assert observer._background_ingest(reader, store, force=True) is None
    assert calls == []

    monkeypatch.setattr(observer, "_background_ingest_due", lambda _store: True)
    assert observer._background_ingest(reader, store, force=True) == 1
    assert calls == [("history", reader, store, True)]


def test_dashboard_expone_binding_y_guardas_hf3(tmp_path, monkeypatch):
    store = engine.PaperStore(str(tmp_path / "paper.db"))
    observer._support_schema(store)
    observer._health(store, "PAPER_FOCUS_COVERAGE", "ROJO", "Foco 0/8", "test")
    observer._health(store, "PPI_BACKGROUND_INGEST", "VERDE", "Lote correcto", "test", True)
    monkeypatch.setattr(dashboard, "DB_PATH", store.path)
    monkeypatch.setattr(dashboard, "MODE", "PRODUCTION_PAPER")
    keys = {item["key"] for item in dashboard._health_components()}
    assert "PAPER_FOCUS_COVERAGE" in keys
    assert "PPI_BACKGROUND_INGEST" in keys
    page = dashboard.motor_page()
    # Both legacy panel import orders must describe the configured mode
    # without falsely promising a mandatory veto or a hypothetical evaluator.
    assert "REPORT_ONLY" in page and "renta fija" in page.lower()
    assert "Would block" not in page and "Would allow" not in page
    assert "PORTÓN ECONÓMICO OBLIGATORIO" not in page


def test_economic_health_full_art_day_and_invalid_receipts(tmp_path, monkeypatch):
    store = engine.PaperStore(str(tmp_path / "economic.db"))
    observer._support_schema(store)
    current = datetime.now(observer.TZ)
    previous = current - timedelta(days=1)
    insert = """INSERT INTO trade_gate_evaluations
        (evaluated_at,decision_key,symbol,technical_gate,ai_gate,
         patrimonial_gate,final_result,reason,paper_id,detail_json)
        VALUES(?,?,'GGAL','APPROVE','NOT_USED','APPROVE',?,'test',NULL,?)"""
    with store.connect() as conn:
        conn.executemany(insert, [
            (current.astimezone(timezone.utc).isoformat(), f"day-{i}", "BLOCKED",
             '{"economics":{"passed":false}}') for i in range(5002)
        ])
        conn.execute(insert, (current.isoformat(), "good", "OPENED_SIMULATED",
                             '{"economics":{"passed":true}}'))
        conn.execute(insert, (previous.isoformat(), "previous", "OPENED_SIMULATED",
                             '{"economics":{"passed":false}}'))
        for i, detail in enumerate(('[]', 'invalid', '{"economics":{"passed":"false"}}')):
            conn.execute(insert, (current.isoformat(), f"invalid-{i}", "OPENED_SIMULATED", detail))
        conn.execute(insert, (current.isoformat(), "no-economics", "HOLD", '{}'))
        conn.execute(insert, (current.isoformat(), "missing-open", "OPENED_SIMULATED", '{}'))
        conn.execute(insert, (current.isoformat(), "missing-verdict-open", "OPENED_SIMULATED", '{"economics":{}}'))
        plan = conn.execute("""EXPLAIN QUERY PLAN SELECT detail_json
            FROM trade_gate_evaluations WHERE julianday(evaluated_at)>=julianday(?)
            AND julianday(evaluated_at)<julianday(?)""",
            (previous.isoformat(), (current+timedelta(days=1)).isoformat())).fetchall()
        assert any("idx_gate_economic_session" in str(tuple(row)) for row in plan)
    assert observer._economic_report_summary(store) == {
        "evaluated": 5003, "passed": 1, "failed": 5002,
        "opened_with_failure": 0, "blocked_with_failure": 5002,
        "invalid_evidence": 5,
    }
    monkeypatch.setenv("PAPER_ECONOMIC_GATE_MODE", "BINDING")
    observer._publish_economic_report_health(store)
    with store.connect() as conn:
        row = conn.execute("SELECT state,detail FROM api_health WHERE component='PAPER_ECONOMIC_GATE_REPORT'").fetchone()
    assert row["state"] == "AMARILLO"
    assert "inválida=5" in row["detail"]


def test_economic_health_does_not_block_scanner_and_uses_existing_cadence(monkeypatch):
    tick, calls, degraded = [100.0], [], []
    fake = object()
    def publish(store):
        assert store is fake
        calls.append(tick[0])
        if tick[0] == 400:
            raise sqlite3.OperationalError('fixture lock')
    monkeypatch.setattr(observer, '_publish_economic_report_health', publish)
    monkeypatch.setattr(observer, '_health', lambda *a, **k: degraded.append((a, k)))
    monkeypatch.setattr(observer, 'READINESS_CHECK_SECONDS', 300)
    last = observer._economic_health_tick(fake, None, clock=lambda: tick[0])
    for t in (101, 110, 399):
        tick[0] = t
        assert observer._economic_health_tick(fake, last, clock=lambda: tick[0]) == last
    tick[0] = 400
    last = observer._economic_health_tick(fake, last, clock=lambda: tick[0])
    assert calls == [100.0, 400]
    assert degraded[0][0][2] == 'AMARILLO' and degraded[0][1]['success'] is False
    tick[0] = 401
    assert observer._economic_health_tick(fake, last, clock=lambda: tick[0]) == last
    # Force a phase transition without waiting a second interval.
    last = observer._economic_health_tick(fake, last, force=True, clock=lambda: tick[0])
    assert calls == [100.0, 400, 401] and last == 401


def test_economic_health_distinguishes_fi_experiment_not_profit(tmp_path, monkeypatch):
    from rc6_fixed_income_paper_model import SCHEMA as model
    store = engine.PaperStore(str(tmp_path / 'fi-econ.db'))
    observer._support_schema(store)
    with store.connect() as conn:
        conn.execute("""INSERT INTO trade_gate_evaluations
            (evaluated_at,decision_key,symbol,technical_gate,ai_gate,patrimonial_gate,final_result,reason,paper_id,detail_json)
            VALUES(?, 'fi', 'AL30','APPROVE','NOT_USED','APPROVE','OPENED_SIMULATED','fixture',NULL,?)""",
            (datetime.now(observer.TZ).isoformat(), json.dumps({'economics': {'passed': True, 'paper_model': model}})))
    monkeypatch.setenv('PAPER_ECONOMIC_GATE_MODE', 'BINDING')
    summary = observer._publish_economic_report_health(store)
    assert summary['fi_experiment_passed'] == 1 and summary['passed'] == 1
    with store.connect() as conn:
        state, detail = conn.execute("SELECT state,detail FROM api_health WHERE component='PAPER_ECONOMIC_GATE_REPORT'").fetchone()
    assert state == 'VERDE' and 'no certifican edge ni pronóstico de ganancia' in detail
    assert 'todas superaron el umbral económico' not in detail


def test_report_only_health_cannot_hide_a_binding_violation(tmp_path, monkeypatch):
    store = engine.PaperStore(str(tmp_path / "binding-health.db"))
    observer._support_schema(store)
    with store.connect() as connection:
        for mode in ("REPORT_ONLY", "BINDING", "SHADOW"):
            connection.execute("""INSERT INTO trade_gate_evaluations
              (evaluated_at,decision_key,symbol,technical_gate,ai_gate,
               patrimonial_gate,final_result,reason,paper_id,detail_json)
              VALUES(?,?,?,?,?,?,?,?,?,?)""",
              (engine.now_iso(), mode, "GGAL", "APPROVE", "NOT_USED", "APPROVE",
               "OPENED_SIMULATED", "fixture", None, json.dumps({"economics":{"passed":False},
                                                                "economics_mode":mode})))
    monkeypatch.setenv("PAPER_ECONOMIC_GATE_MODE", "REPORT_ONLY")
    result = observer._publish_economic_report_health(store)
    assert result["opened_with_failure"] == 3
    assert result["binding_opened_with_failure"] == 1
    assert "unknown_mode_opened_with_failure" not in result
    with store.connect() as connection:
        row = connection.execute("SELECT state FROM api_health WHERE component='PAPER_ECONOMIC_GATE_REPORT'").fetchone()
        assert row[0] == "ROJO"
        assert not connection.execute("SELECT 1 FROM api_health WHERE component='PAPER_ECONOMIC_GATE_SHADOW'").fetchone()
        assert connection.execute("SELECT count(*) FROM trade_gate_evaluations").fetchone()[0] == 3
