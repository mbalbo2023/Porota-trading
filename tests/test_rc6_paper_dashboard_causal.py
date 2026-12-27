"""Regression for the causal PAPER decisions, exits and trajectories in #1093."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import time

import pytest

from be_paper_engine import PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from rc6_trader_dashboard import paper_evidence, view_common
from rc6_trader_dashboard.projection import Projection, Store
from test_production_paper_v1634 import quote
from tests import test_rc6_303_debt_horizon as native_debt

model_env = native_debt.model_env
route = native_debt.route

BASE = datetime(2026, 12, 2, 15, 13, tzinfo=timezone.utc)


def at(seconds=0):
    return BASE + timedelta(seconds=seconds)


def event(symbol="GGAL", price="100", seconds=0, **kwargs):
    return quote(symbol, price, at=at(seconds).isoformat(), **kwargs)


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_CACHE_PATH", str(tmp_path / "cache.json"))
    return PaperStore(str(tmp_path / "paper.db"))


def decision_rows(ledger):
    with Store(ledger.path, now=at(300)) as store:
        page = Projection(store).decisions()
        assert page.state == "AVAILABLE"
        return {r["symbol"]: r for r in page.rows}


def position(ledger, seconds=0, *, closed=False):
    with Store(ledger.path, now=at(seconds)) as store:
        return Projection(store).positions(closed=closed).rows[0]


def test_admission_reader_state_is_captured_at_decision_and_survives_recovery(ledger):
    broker = PaperBroker(ledger, require_supervisor=True)
    for symbol, seconds, health, heartbeat in (("BMA", 0, "DEGRADED", 0),
                                              ("PAMP", 60, "READY", 20),
                                              ("YPFD", 120, "READY", 120)):
        q = event(symbol, seconds=seconds)
        with ledger.connect() as db:
            db.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (q.observed_at,))
            db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,?,?)",
                       (at(heartbeat).isoformat(), health, "libro pendiente" if health != "READY" else "lectura completa"))
        broker.on_quote(q)
    decisions = decision_rows(ledger)
    for symbol, cause, heartbeat in (("BMA", "EXIT_READER_UNAVAILABLE", 0), ("PAMP", "EXIT_READER_STALE", 20)):
        row = decisions[symbol]
        assert [row[k] for k in ("symbol","family","market","currency","settlement")] == [symbol,"ACCIONES","BYMA","ARS","A-24HS"]
        assert row["reason"] == row["exit_admission"]["reason"] == cause
        assert row["exit_admission"]["reader_heartbeat_at"] == at(heartbeat).isoformat()
        assert row["exit_admission"]["evaluated_at"] == row["decided_at"]
        assert row["economics"] == "NOT_EVALUATED" and row["first_filter"]
    assert decisions["YPFD"]["reason"] not in {"EXIT_READER_UNAVAILABLE", "EXIT_READER_STALE"}
    assert decisions["BMA"]["exit_admission"]["reader_state"] == "DEGRADED"


@pytest.mark.parametrize("cause", ["BASELINE_SCORE_THRESHOLD", "SIGNAL_EVENT_SPAN_INSUFFICIENT"])
def test_hold_reports_effective_filter_and_skipped_economics(ledger, cause):
    q = event("TEST")
    ledger.record_decision("hold", q, "HOLD", Decimal(0), cause, {"reason_code":cause})
    row = decision_rows(ledger)["TEST"]
    assert row["economics"] == "NOT_EVALUATED"
    assert row["first_filter"] == paper_evidence.HOLD_REASONS[cause]


def test_candidate_retains_decision_quote_before_and_after_later_gate(ledger):
    q = event("CEPU")
    later = event("CEPU", seconds=8)
    ledger.record_decision("cepu", q, "BUY", Decimal(".7"), "ENTRY", {})
    candidate = decision_rows(ledger)["CEPU"]
    assert candidate["result_display"] == "BUY_CANDIDATE"
    assert candidate["economics"] == "NO_VERIFICADO"
    assert candidate["identity"] and candidate["settlement"] == "A-24HS"
    assert candidate["receipt_clock"] == q.observed_at
    assert candidate["source"].endswith("paper_causal_decision_freezes")

    ledger.record_gates(later, "cepu", "APPROVE", "NOT_USED", "BLOCKED", "BLOCKED", "Límite de exposición",
                        detail={"economics": {"passed": True}})
    decided = decision_rows(ledger)["CEPU"]
    assert decided["result_display"] == "BLOCKED"
    assert decided["economics"] == "PASS" and decided["risk"] == "BLOCKED"
    assert decided["receipt_clock"] == q.observed_at


def test_buy_blocked_by_opening_authority_reports_economics_skipped(ledger, monkeypatch):
    broker = PaperBroker(ledger)
    monkeypatch.setattr(broker, "decide", lambda _q: ("BUY", Decimal(".8"), "Candidata", {}))
    monkeypatch.setattr(broker, "_candidate_economics", lambda *_: pytest.fail("economics reached"))
    q = event()
    broker.on_quote(q, allow_new_openings=False, evaluate_when_blocked=True,
                    opening_block_reason="SCANNER_INFEASIBLE")
    row = decision_rows(ledger)[q.symbol]
    assert (row["action"], row["result_display"], row["economics"]) == ("BUY", "BLOCKED", "NOT_EVALUATED")
    assert row["first_filter"] == paper_evidence.HOLD_REASONS["SCANNER_INFEASIBLE"]
    assert "economics_detail" not in row


def test_historical_observation_keeps_recorded_signal_without_inventing_scanner_reason(ledger):
    broker = PaperBroker(ledger)
    q = event("AAPL")
    broker.record_observation_rejection(q, "IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY", observed_signal=(
        "HOLD", Decimal(".54"), "Puntaje insuficiente",
        {"entry_gate_trace": {"first_veto": "BASELINE_SCORE_THRESHOLD"}}))
    row = decision_rows(ledger)[q.symbol]
    assert (row["result_display"], row["signal"], row["score"]) == ("OBSERVATION_ONLY", "HOLD", "0.54")
    assert row["first_filter"] == paper_evidence.HOLD_REASONS["IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY"]
    assert row["observed_signal_reason"] == paper_evidence.HOLD_REASONS["BASELINE_SCORE_THRESHOLD"]
    assert "no acredita el motivo original" in row["scanner_opening_reason"]
    with ledger.connect() as db:
        db.execute("UPDATE decision_evidence_snapshots SET payload_sha256='invalid'")
    row = decision_rows(ledger)[q.symbol]
    assert row["result_display"] == "OBSERVATION_ONLY" and row["signal"] == "NO_VERIFICADO"
    assert row["score"] is None


def test_verifying_exit_reports_the_reader_state_and_clock_at_decision(ledger):
    from rc6_trader_dashboard.navigation import BY_KEY
    from rc6_trader_dashboard.views_live import render

    q = event("BBAR", seconds=4)
    broker = PaperBroker(ledger, require_supervisor=True)
    with ledger.connect() as db:
        db.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (at().isoformat(),))
        db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,'VERIFYING','Recorriendo posiciones abiertas')",
                   (at().isoformat(),))
    broker.on_quote(q)
    row = decision_rows(ledger)["BBAR"]
    assert row["reason"] == "EXIT_READER_UNAVAILABLE" and row["signal"] == "NOT_EVALUATED"
    assert "ronda aún no acreditaba nuevas entradas" in row["first_filter"]
    with Store(ledger.path, now=at(4)) as store:
        html = render(Projection(store), BY_KEY["en-vivo"], "decisiones")
    assert "Verificando posiciones abiertas" in html
    assert "Último latido" in html and "02/12 12:13:00 ART" in html


@pytest.mark.parametrize("detail,state", [({"passed":False,"reason_code":"TOO_EXPENSIVE"},"FAIL"),
                                           ({"passed":True,"entry_cost":"1.25"},"PASS"),
                                           ({"quantity_pending":True,"passed":None},"PENDING_QUANTITY")])
def test_buy_economics_native_gate_contract(ledger, detail, state):
    q = event()
    ledger.record_decision("candidate", q, "BUY", Decimal(".8"), "ENTRY", {})
    ledger.record_gates(q, "candidate", "APPROVE", "NOT_USED", "APPROVE", "OBSERVATION_ONLY", "ENTRY",
                        detail={"economics":detail, "economics_mode":"REPORT_ONLY"})
    row = decision_rows(ledger)[q.symbol]
    assert row["economics"] == state
    assert row["economics_detail"]["modo"] == "REPORT_ONLY"
    assert {k:row["economics_detail"].get(k) for k in detail} == detail


def test_legacy_identity_hash_conflict_and_future_quote(ledger):
    for symbol, currency in (("LEGACY","USD"),("CONFLICT","USD"),("BAD_HASH","ARS"),("FUTURE",None)):
        q = event(symbol)
        features = {"family":"ACCIONES","market":"BYMA","settlement":"A-24HS"}
        if currency:
            features["currency"] = currency
        ledger.record_decision(symbol, q, "HOLD", Decimal(0), "HOLD_FIXTURE", features)
    with ledger.connect() as db:
        db.execute("DELETE FROM decision_evidence_snapshots WHERE decision_key='LEGACY'")
        db.execute("UPDATE decision_evidence_snapshots SET payload_sha256='invalid' WHERE decision_key='BAD_HASH'")
        db.execute("UPDATE paper_decisions SET decided_at=? WHERE decision_key='FUTURE'", (at(-60).isoformat(),))
    rows = decision_rows(ledger)
    assert rows["LEGACY"]["currency"] == "USD" and rows["LEGACY"]["provider_clock"] is None
    assert rows["LEGACY"]["source"] == "paper_decisions" and rows["LEGACY"]["family"] == "ACCIONES"
    assert rows["CONFLICT"]["currency"] is None and "contradice" in rows["CONFLICT"]["identity_reason"]
    assert rows["BAD_HASH"]["currency"] == "ARS" and rows["BAD_HASH"]["evidence"] == {}
    assert rows["FUTURE"]["family"] == "ACCIONES" and rows["FUTURE"]["currency"] is None
    assert rows["FUTURE"]["receipt_clock"] is None and not rows["FUTURE"].get("liquidity")


def test_large_but_bounded_native_receipt_still_certifies_identity(ledger):
    ledger.record_decision("large", event(), "HOLD", Decimal(0), "TEST", {"padding": "z" * 40000})
    row = decision_rows(ledger)["GGAL"]
    assert row["currency"] == "ARS" and row["provider_clock"] == at().isoformat()


def test_position_stop_first_crossing_partial_fills_rebound_and_historical_measurement(ledger):
    broker = PaperBroker(ledger, session_policy=PaperSessionPolicy())
    opened, _, key = broker._open(event(), Decimal(".8"), {})
    assert opened
    initial, = ledger.open_positions()
    # Native spot depth from the IOL normalizer uses the IOL_REST source value.
    iol = lambda q: replace(q, metadata_source="IOL_REST")
    entry_book = iol(event())
    ledger.add_quote(entry_book)
    ledger.add_quote(replace(entry_book, observed_at=at(1).isoformat()))
    ledger.add_quote(iol(event("OTHER", price="200", seconds=2)))
    ledger.add_quote(replace(iol(event(price="200", seconds=5)), currency="USD"))
    ledger.add_quote(replace(iol(event(price="400", seconds=6)), metadata_source="PPI_CATALOG:PRIMARY"))
    ledger.add_quote(iol(event(price="300", seconds=-1)))
    with ledger.connect() as db:
        db.execute("INSERT OR REPLACE INTO paper_position_marks VALUES(?,?,?,?)",
                   (key, "100.25", at().isoformat(), at(1).isoformat()))
    row = position(ledger, 10)
    assert row["side"] == "LONG" and row["unit"] == "acciones"
    assert row["mark"] == "100.25" and row["mark_recorded_at"] == at(1).isoformat()
    assert Decimal(row["exit_quote_price"]) == Decimal("99.90")
    assert row["paid_exit_cost"] == "0" and row["sale_summary"] == "Sin ventas parciales"
    assert row["entry_authority"] and row["maxhold_at"] and row["eod_at"]
    assert Decimal(row["estimated_exit_cost"]) > 0
    assert row["trajectory_coverage"]["libros válidos"] == 1
    assert row["trajectory_coverage"]["recapturas idénticas"] == 1
    reasons = row["trajectory_coverage"]["motivos de descarte"]
    assert reasons["solo identidad de catálogo, sin recibo del libro"] == 1
    assert sum(reasons.values()) == row["trajectory_coverage"]["descartados"]
    assert position(ledger, 140)["executable_mark"] == "NO_VERIFICADO"

    def supervise(q):
        ledger.add_quote(q)
        sup = PositionExitSupervisor(broker, clock_fn=lambda:q.observed_at)
        active, = ledger.open_positions()
        return sup.supervise(active,q,q.observed_at)

    stop = iol(event(price="96",seconds=60,bid_size="0"))
    partial = iol(event(price="101",seconds=80,bid_size="20"))
    final = iol(event(price="102",seconds=110,bid_size="10000"))
    assert supervise(stop).state == "EXIT_PENDING_NO_LIQUIDITY"
    assert supervise(partial).state == "EXIT_PARTIAL"
    after_partial = position(ledger, 85)
    assert Decimal(after_partial["remaining_quantity"]) < Decimal(initial["quantity"])
    assert after_partial["trigger"]["book_at"] == stop.book_at and Decimal(after_partial["paid_exit_cost"]) > 0
    assert after_partial["exit_original_assessment"]["price_state"] == paper_evidence.EXIT_REASONS["STOP_PAPER"]
    assert after_partial["exit_latest_assessment"]["evaluated_at"] == partial.observed_at
    assert after_partial["exit_latest_assessment"]["price_state"] == "Bid dentro de los umbrales"
    assert after_partial["exit_remaining_before"] == initial["quantity"]
    assert after_partial["exit_first_fill_latency_ms"] == 20000
    assert supervise(final).state == "CLOSED"
    ledger.add_quote(iol(event(price="700",seconds=120)))
    closed = position(ledger, 160, closed=True)
    assert closed["close_reason"] == "STOP_PAPER" and closed["trigger"]["market_source"] == "IOL_REST"
    assert closed["trigger"]["bid"] == str(stop.bid) and closed["trigger"]["bid_size"] == "0"
    assert closed["trigger"]["threshold_price"] == initial["stop_price"]
    assert closed["exit_original_cause"] == "STOP_PAPER"
    assert closed["exit_latest_assessment"]["book_at"] == final.book_at
    assert closed["exit_remaining_before"] == after_partial["remaining_quantity"]
    assert closed["remaining_quantity"] == "0"
    assert closed["exit_final_fill_latency_ms"] == 50000
    assert [f["hora"] for f in closed["exit_fills"]] == [partial.observed_at,final.observed_at]
    assert sum(Decimal(f["cantidad"]) for f in closed["exit_fills"]) == Decimal(initial["quantity"])
    assert len({f.label for f in view_common.CLOSES}) == len(view_common.CLOSES)

    from bs4 import BeautifulSoup
    from rc6_trader_dashboard.components import value_html
    from rc6_trader_dashboard.navigation import BY_KEY
    from rc6_trader_dashboard.views_live import render

    with Store(ledger.path, now=at(160)) as store:
        document = render(Projection(store), BY_KEY["en-vivo"], "cierres")
    dialog = BeautifulSoup(document, "html.parser").select_one("tr[data-row] dialog")
    details = {group.dt.get_text(): group.dd for group in dialog.select(".dialog-body > .facts > div")}
    assert details["Instrumento"].get_text() == closed["symbol"] and "Ticker" not in details
    assert all(label in details for label in ("Familia", "Mercado", "Moneda", "Settlement"))
    assert details["Permanencia máxima registrada al abrir"].time["datetime"] == closed["maxhold_at"]
    assert details["Salida de fin de rueda registrada al abrir"].time["datetime"] == closed["eod_at"]
    sales = details["Ventas simuladas"].select("ol > li")
    assert len(sales) == len(closed["exit_fills"])
    assert details["Ventas simuladas"].parent.get("class") == ["exit-fills-fact"]
    for recorded, sale in zip(closed["exit_fills"], sales):
        shown = {group.dt.get_text(): group.dd for group in sale.select("dl.facts > div")}
        assert shown["Asiento del ledger"].get_text() == str(recorded["asiento"])
        assert shown["Hora de ejecución"].time["datetime"] == recorded["hora"]
        assert shown["Hora de ejecución"].time.get_text().endswith(" ART")
        for label, amount in (("Cantidad ejecutada", "cantidad"), ("Precio de ejecución", "precio"),
                              ("Costo de la venta", "costo")):
            assert Decimal(shown[label].data["value"]) == Decimal(recorded[amount])
        assert shown["Precio de ejecución"].select_one(".currency").get_text() == closed["currency"]
        assert shown["Costo de la venta"].select_one(".currency").get_text() == closed["currency"]
    fills_field = next(field for field in view_common.CLOSE_DETAIL(closed) if field.key == "exit_fills")
    assert closed["exit_fills_reason"] in value_html({**closed, "exit_fills": []}, fills_field)
    assert closed["entry_authority"] and closed["expected_economics"] and closed["admission_at"]
    assert Decimal(closed["realized_net_return"]).is_finite()
    assert closed["trajectory_coverage"]["libros válidos"] == 3 and Decimal(closed["mfe"]) < 3
    assert Decimal(closed["mae"]) < 0 < Decimal(closed["mfe"])
    # Pre-upgrade closed lots can recover observed outcomes but have no durable first trigger.
    with ledger.connect() as db:
        db.execute("DELETE FROM paper_exit_triggers WHERE paper_id=?", (key,))
        db.execute("DELETE FROM paper_exit_assessments WHERE paper_id=?", (key,))
    historical = position(ledger, 200, closed=True)
    assert historical["trigger"] is None and "histórica" in historical["trigger_reason"]
    assert (historical["mae"],historical["mfe"]) == (closed["mae"],closed["mfe"])
    assert historical["trigger_reason"] and historical["trajectory_coverage"] == closed["trajectory_coverage"]
    assert "exit_original_assessment" not in historical and historical["exit_first_fill_latency_ms"] == 20000


@pytest.mark.parametrize("price,observed", [("90", "STOP_PAPER"), ("120", "TAKE_PROFIT_PAPER")])
def test_time_priority_does_not_hide_simultaneous_price_crossing(ledger, price, observed):
    policy = PaperSessionPolicy()
    broker = PaperBroker(ledger, session_policy=policy)
    assert broker._open(event(), Decimal(".8"), {})[0]
    active, = ledger.open_positions()
    # 16:55 ART: session exit and max hold have elapsed. Use a book with
    # independent source, receipt and evaluation clocks and zero depth.
    book_time = datetime.fromisoformat("2026-12-02T16:55:00-03:00")
    receive_time = book_time + timedelta(milliseconds=250)
    eval_time = receive_time + timedelta(milliseconds=500)
    book = replace(quote(price=price, at=book_time.isoformat(), bid_size="0"),
                   observed_at=receive_time.isoformat())
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: eval_time, session_policy=policy,
                                        max_hold_minutes=60)
    result = supervisor.supervise(active, book, eval_time.isoformat())
    assert (result.cause, result.state) == ("EOD_PAPER", "EXIT_PENDING_NO_LIQUIDITY")
    with Store(ledger.path, now=eval_time) as store:
        row, = Projection(store).positions().rows
    original = row["exit_original_assessment"]
    assert row["exit_original_cause"] == "EOD_PAPER" and row["trigger"] is None
    assert original["time_rules"] == "EOD_PAPER · MAX_HOLD_PAPER"
    assert original["price_state"] == paper_evidence.EXIT_REASONS[observed]
    assert original["bid"] == str(book.bid) and original["bid_size"] == "0"
    assert original["book_to_receipt_ms"] == 250 and original["receipt_to_exit_ms"] == 500
    assert row["remaining_quantity"] == active["quantity"]
    assert "exit_final_fill_latency_ms" not in row


def test_ask_short_and_contradictory_or_late_book_excluded(ledger):
    row = {"paper_id":"synthetic-short","symbol":"GGAL","asset_class":"ACCIONES","market":"BYMA",
           "currency":"ARS","settlement":"A-24HS","opened_at":at().isoformat(),"entry_price":"100"}
    originals = [event(price="90", seconds=1),event(price="130", seconds=2),event(price="135", seconds=2),
                 event(price="160", seconds=-1),event(price="180", seconds=400)]
    for q in originals:
        ledger.add_quote(replace(q, metadata_source="IOL_REST"))
    with Store(ledger.path, now=at(20)) as store:
        result = paper_evidence.book_window(store,row,"SHORT",at(20),120,time.monotonic()+2)
    assert result["trajectory_coverage"]["libros válidos"] == 1
    assert result["trajectory_coverage"]["relojes contradictorios"] == 1
    assert Decimal(result["mfe"]) == Decimal("9.90") and result["executable_mark"] == "NO_VERIFICADO"


@pytest.mark.parametrize("family,cause", [("BONOS", "STOP_PAPER"), ("OBLIGACIONES", "STOP_PAPER"),
                                         ("BONOS", "MAX_HOLD_PAPER")])
def test_signed_native_intent_persisted_before_immediate_close(tmp_path, monkeypatch, family, cause):
    from test_rc6_fi_market_sale_authority import setup, AT, MILLISECOND, RELEASE
    import rc6_fixed_income_sale_authority as authority
    import rc6_paper_causal_decision_receipt as receipt
    store, key, signer, _, book, _, _ = setup(tmp_path,monkeypatch,ticker="AL30" if family=="BONOS" else "ON01",
                                              family=family,prepare=False)
    with store.connect() as db:
        db.execute("UPDATE paper_positions SET stop_price='100' WHERE paper_id=?",(key,))
    p, = store.open_positions()
    q = store.latest_quote(p)
    def signed_after_decision(decision):
        with store.connect() as db:
            assert db.execute("SELECT cause FROM paper_exit_intents WHERE paper_id=?", (key,)).fetchone()[0] == cause
            original = db.execute("SELECT evidence_json FROM paper_exit_assessments WHERE paper_id=? AND phase='ORIGINAL'",
                                  (key,)).fetchone()
            assert f'"bid":"{q.bid}"' in original[0]
        assert receipt.attest_after_commit(store.path, decision_key=decision, signing_key_path=signer,
                                           expected_release_sha256=RELEASE)["signature_created"]
        book(30, 100)
        return authority.attest_market_sale_book2(store.path,decision_key=decision,signing_key_path=signer,release=RELEASE)
    when = (AT+50*MILLISECOND).isoformat()
    broker = PaperBroker(store,clock_fn=lambda:when,market_sale_witness=signed_after_decision)
    result = PositionExitSupervisor(broker,clock_fn=lambda:when,
                                    max_hold_minutes=100000 if cause == "STOP_PAPER" else 1).supervise(
        p,q,(AT+10*MILLISECOND).isoformat())
    assert (result.state,result.cause)==("CLOSED",cause)
    with store.connect() as db:
        trigger = db.execute("SELECT * FROM paper_exit_triggers WHERE paper_id=?",(key,)).fetchone()
    if cause == "STOP_PAPER":
        assert (trigger["cause"],trigger["threshold_price"],trigger["book_at"],trigger["market_source"]) == (
            cause,"100",q.book_at,"PPI")
    else:
        assert trigger is None
    with Store(store.path, now=AT+50*MILLISECOND) as ro:
        displayed = Projection(ro).positions(closed=True).rows[0]
    assert displayed["close_reason"] == "FI_PAPER_MARKET_SALE_MODELED_SETTLEMENT"
    assert displayed["exit_original_cause"] == cause and displayed["exit_fills"]
    assert displayed["exit_original_assessment"]["price_state"] == paper_evidence.EXIT_REASONS["STOP_PAPER"]


def test_legacy_fi_sale_without_trigger_cannot_attribute_a_later_book(tmp_path, monkeypatch):
    from test_rc6_fi_market_sale_authority import setup, AT, MILLISECOND
    from rc6_fixed_income_sale_authority import prepare_market_sale

    store, key, _, _, _, _, _ = setup(tmp_path,monkeypatch,ticker="AL30",family="BONOS",prepare=False)
    with store.connect() as db:
        db.execute("UPDATE paper_positions SET stop_price='100' WHERE paper_id=?", (key,))
    active, = store.open_positions()
    book = store.latest_quote(active)
    prepare_market_sale(store, active, book, "STOP_PAPER", AT+10*MILLISECOND)
    later = (AT+50*MILLISECOND).isoformat()
    broker = PaperBroker(store, clock_fn=lambda:later)
    outcome = PositionExitSupervisor(broker,clock_fn=lambda:later,max_hold_minutes=100000).supervise(active,book,later)
    assert outcome.cause == "STOP_PAPER"
    with store.connect() as db:
        assert db.execute("SELECT 1 FROM paper_exit_triggers WHERE paper_id=?",(key,)).fetchone() is None


def test_take_profit_preserves_unidentified_source_without_using_catalog(ledger):
    broker = PaperBroker(ledger)
    assert broker._open(event(),Decimal(".8"),{})[0]
    p, = ledger.open_positions()
    q = replace(event(price="130",seconds=15,bid_size="0"),metadata_source="PPI_CATALOG:PRIMARY")
    result = PositionExitSupervisor(broker,clock_fn=lambda:q.observed_at).supervise(p,q,q.observed_at)
    assert result.cause == "TAKE_PROFIT_PAPER"
    with ledger.connect() as db:
        trigger = db.execute("SELECT * FROM paper_exit_triggers WHERE paper_id=?",(p["paper_id"],)).fetchone()
    assert trigger["threshold_price"] == p["target_price"] and trigger["market_source"] is None


def test_decision_drawer_renders_the_five_identity_parts_and_first_filter(ledger):
    from rc6_trader_dashboard.views_live import render
    from rc6_trader_dashboard.navigation import BY_KEY

    ledger.record_decision("render",event(),"HOLD",Decimal(0),"EXIT_READER_UNAVAILABLE",{})
    with Store(ledger.path,now=at()) as ro:
        html = render(Projection(ro),BY_KEY["en-vivo"],"decisiones")
    for text in ("GGAL","ACCIONES","BYMA","ARS","A-24HS","Sin evaluar","El lector de salidas"):
        assert text in html


def test_decision_drawer_distinguishes_record_origin_from_quote_provenance(ledger):
    from bs4 import BeautifulSoup
    from rc6_trader_dashboard.views_live import render
    from rc6_trader_dashboard.navigation import BY_KEY

    for symbol in ("NATIVE", "LEGACY", "CONFLICT"):
        currency = "USD" if symbol == "CONFLICT" else "ARS"
        ledger.record_decision(symbol, event(symbol), "HOLD", Decimal(0), "HOLD_FIXTURE",
                               {"currency": currency, "family": "ACCIONES", "market":"BYMA", "settlement":"A-24HS"})
    with ledger.connect() as db:
        db.execute("DELETE FROM decision_evidence_snapshots WHERE decision_key='LEGACY'")
        db.execute("UPDATE paper_decisions SET source='LEGACY_IMPORT' WHERE decision_key='LEGACY'")
        origins = dict(db.execute("SELECT symbol,source FROM paper_decisions"))
    expected = {"NATIVE": "paper_decisions + decision_evidence_snapshots",
                "LEGACY": "paper_decisions", "CONFLICT": "paper_decisions (recibo en conflicto)"}
    rows = decision_rows(ledger)
    assert {s: row["decision_source"] for s,row in rows.items()} == origins
    assert {s: row["source"] for s,row in rows.items()} == expected
    with Store(ledger.path, now=at()) as ro:
        doc = BeautifulSoup(render(Projection(ro), BY_KEY["en-vivo"], "decisiones"), "html.parser")
    for row in doc.select("tr[data-row=true]"):
        symbol = row.select_one('td[data-label="Instrumento"]').get_text(" ", strip=True)
        dialog = row.select_one("dialog")
        assert dialog.select_one(".dialog-heading h3").get_text(" ", strip=True).endswith(" · " + symbol)
        fields = {dt.get_text(" ", strip=True):dt.find_next_sibling("dd").get_text(" ", strip=True)
                  for dt in dialog.select(".dialog-body > dl > div > dt")}
        assert fields["Origen del registro de decisión"] == origins[symbol]
        assert fields["Fuente de identidad y cotización"] == expected[symbol]
        assert "Fuente" not in fields
    assert "El origen del registro identifica el productor declarado" in doc.get_text(" ", strip=True)


@pytest.mark.parametrize("state, detail, explanation", [
    ("WAITING_MARKET", "", "esperaba la apertura del mercado de contado"),
    ("DEGRADED", "0 errores de lectura de abiertas; round_seconds=5.251490; critical_cadence_seconds=5; "
     "provider=IOL_REST; open_positions=2; verified_books=2; budget_round=NO_VERIFICADO",
     "5,251490 s y superó el límite de 5 s"),
    ("DEGRADED", "0 errores de lectura de abiertas; round_seconds=1.664421; critical_cadence_seconds=5; "
     "provider=IOL_REST; open_positions=1; verified_books=1; budget_round=NO_VERIFICADO",
     "ronda de salidas quedó degradada"),
    ("DEGRADED", "round_seconds=9; critical_cadence_seconds=5; round_seconds=1; token=hidden",
     "ronda de salidas quedó degradada"),
    ("DEGRADED", "malformed", "ronda de salidas quedó degradada"),
])
def test_exit_reader_round_clock_from_native_receipt(ledger, state, detail, explanation):
    from rc6_trader_dashboard.navigation import BY_KEY
    from rc6_trader_dashboard.views_live import render

    q = event("ALUA", seconds=1)
    with ledger.connect() as db:
        db.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (q.observed_at,))
        db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,?,?)", (q.observed_at,state,detail))
    PaperBroker(ledger, require_supervisor=True).on_quote(q)
    with ledger.connect() as db:
        db.execute("UPDATE paper_exit_reader_state SET state='READY',detail=''")
    row = decision_rows(ledger)["ALUA"]
    assert row["reason"] == "EXIT_READER_UNAVAILABLE" and row["signal"] == "NOT_EVALUATED"
    assert explanation in row["first_filter"]
    with Store(ledger.path, now=at(15)) as store:
        html = render(Projection(store), BY_KEY["en-vivo"], "decisiones")
        assert explanation in html and "token=hidden" not in html
    with ledger.connect() as db:
        db.execute("UPDATE decision_evidence_snapshots SET payload_sha256='broken'")
    assert explanation not in decision_rows(ledger)["ALUA"]["first_filter"]


def fi_permission(**overrides):
    from rc6_fixed_income_paper_model import SCHEMA
    return {"passed":True, "paper_model":SCHEMA, "scenario_is_forecast":False,
            "entry_outlay":"1744.116640", "full_principal_risk":"1744.116640",
            "observed_liquidation_cash":"1722.283360","observed_liquidation_net":"-21.833280",
            "modeled_tariff":"PAPER_COST_SCHEDULE_ACCOUNT_UNVERIFIED", **overrides}


@pytest.mark.parametrize("family", ["BONOS", "LETRAS", "OBLIGACIONES"])
def test_liquidity_experiment_does_not_display_a_positive_return_gate(ledger, family):
    from rc6_trader_dashboard.navigation import BY_KEY
    from rc6_trader_dashboard.views_live import render
    q = replace(event("YM34O"), asset_class=family)
    ledger.record_decision("native-buy", q, "BUY", Decimal(".8"), "ENTRY", {})
    ledger.record_gates(q, "native-buy", "APPROVE", "NOT_USED", "APPROVE", "OBSERVATION_ONLY", "ENTRY",
                        detail={"economics":fi_permission()})
    row = decision_rows(ledger)[q.symbol]
    assert row["economics"] == "FI_LIQUIDITY_EXPERIMENT_ONLY"
    assert row["economics_detail"]["passed"] is True
    assert row["economics_detail"]["observed_liquidation_net"] == "-21.833280"
    assert "sin pronóstico" in row["economics_reason"]
    with Store(ledger.path, now=at(4)) as store:
        html = render(Projection(store), BY_KEY["en-vivo"], "decisiones")
    assert "Prueba de liquidez PAPER" in html and "-21.833280" in html
    assert "data-status='FI_LIQUIDITY_EXPERIMENT_ONLY'" in html


@pytest.mark.parametrize("override", [
    {"scenario_is_forecast":0}, {"entry_outlay":True}, {"full_principal_risk":"0"},
    {"observed_liquidation_cash":"NaN"}, {"observed_liquidation_cash":"-1"},
    {"observed_liquidation_net":"12.0000"}, {"observed_liquidation_net":"-0.01"},
    {"observed_liquidation_net":"1e9999999999"}, {"passed":1},
])
def test_inconsistent_fi_diagnostic_cannot_emit_a_green_badge(override):
    row = dict(action="BUY",family="OBLIGACIONES",currency="ARS",market="BYMA",settlement="A-24HS")
    paper_evidence._economics_terms(row, {"economics":fi_permission(**override)})
    assert row["economics"] == "ECONOMICS_UNAVAILABLE"
    assert "observed_liquidation_net" not in row["economics_detail"]


def test_model_permission_requires_a_matching_family_and_a_real_boolean():
    row = dict(action="BUY",family="ACCIONES",currency="ARS",market="BYMA",settlement="A-24HS")
    paper_evidence._economics_terms(row, {"economics":fi_permission()})
    assert row["economics"] == "ECONOMICS_UNAVAILABLE"
    paper_evidence._economics_terms(row, {"economics":fi_permission(passed=False)})
    assert row["economics"] == "FAIL"


def test_native_debt_entry_shows_its_actual_simulated_liquidation(route):
    import json

    ledger, held, _, _, _, _, http, _ = route
    with Store(ledger.path, now=http.now) as store:
        rows = Projection(store).decisions().rows
    decision, = [r for r in rows if r["action"] == "BUY" and r["symbol"] == held["symbol"]]
    entry = json.loads(held["features_json"])["economics"]
    assert decision["economics"] == "FI_LIQUIDITY_EXPERIMENT_ONLY"
    assert decision["economics_detail"]["observed_liquidation_net"] == entry["observed_liquidation_net"]
    assert Decimal(entry["observed_liquidation_net"]) < 0


def test_native_debt_position_economic_scope_is_not_a_forecast(route):
    import json
    ledger, held, _, _, _, _, http, _ = route
    with Store(ledger.path, now=http.now) as store:
        rows = Projection(store).positions().rows
    position, = [p for p in rows if p["paper_id"] == held["paper_id"]]
    terms = json.loads(held["features_json"])["economics"]
    assert position["entry_authority"]
    assert position["entry_economic_scope"] == "FI_LIQUIDITY_EXPERIMENT_ONLY"
    assert position["expected_economics"] is None
    assert position["observed_liquidation_net"] == terms["observed_liquidation_net"]
    assert "sin pronóstico" in position["entry_economic_scope_reason"]
    from rc6_trader_dashboard.components import definition_list
    html = definition_list(position, view_common.POSITION_DETAIL(position))
    assert "Prueba de liquidez PAPER" in html and "sin pronóstico" in html


def test_native_debt_position_scope_requires_frozen_receipt(route):
    ledger, held, _, _, _, _, http, _ = route
    with ledger.connect() as db:
        db.execute("UPDATE decision_evidence_snapshots SET payload_sha256='broken'")
    with Store(ledger.path, now=http.now) as store:
        rows = Projection(store).positions().rows
    position, = [p for p in rows if p["paper_id"] == held["paper_id"]]
    assert not position["entry_authority"]
    assert position["entry_economic_scope"] == "NO_VERIFICADO"
    assert not position.get("expected_economics")
    assert "observed_liquidation_net" not in position
