"""Acceptance of the final canonical callers over real synthetic PAPER ledgers."""
from dataclasses import replace
from datetime import datetime, timedelta
import hashlib
import json


from be_paper_engine import D, NativeSignalPrices, PaperBroker
from tests.fixtures.rc6_paper_market_fixtures import make_store, quote, OPEN
from tests.test_rc6_future_programming_complete import broker as future_broker, quote as future_quote, OPEN_AT


def _snapshots(store):
    with store.connect() as connection:
        rows = connection.execute("SELECT payload_json,payload_sha256 FROM decision_evidence_snapshots ORDER BY rowid").fetchall()
    for row in rows:
        assert hashlib.sha256(row[0].encode()).hexdigest() == row[1]
    return [(value, row[1]) for row in rows
            if (value := json.loads(row[0])).get("capture_phase") != "ATOMIC_PAPER_ADMISSION"]


def test_price_vector_captures_same_native_rows_without_mutable_reconstruction(tmp_path):
    store, assets = make_store(tmp_path, count=1)
    at = OPEN + timedelta(minutes=2)
    first = quote(assets[0], at - timedelta(minutes=1), bid="100", ask="100.1")
    second = quote(assets[0], at, bid="101", ask="101.1")
    store.add_quote(first)
    store.add_quote(second)
    store.add_quote(replace(second, last=D("102"), observed_at=(at + timedelta(seconds=1)).isoformat()))
    # A later receipt for the same native trade cannot leak into this decision.
    store.add_quote(replace(second, currency="USD", last=D("999")))
    values = store.signal_prices(second, at)
    assert isinstance(values, NativeSignalPrices) and values == [D("100"), D("101")]
    assert [row["price"] for row in values.observations] == ["100", "101"]
    assert all(row["currency"] == "ARS" and row["source"] for row in values.observations)
    assert all(datetime.fromisoformat(row["source_at"]) <= datetime.fromisoformat(row["received_at"]) <= at
               for row in values.observations)
    with store.connect() as connection:
        connection.execute("UPDATE market_snapshots SET last='888'")
    assert values == [D("100"), D("101")]
    assert [row["price"] for row in values.observations] == ["100", "101"]


def test_specialized_future_native_clocks_and_vector_survive_decision_capture(tmp_path, monkeypatch):
    start = datetime.fromisoformat(OPEN_AT)
    clock = [start.isoformat()]
    b = future_broker(tmp_path, clock)
    for minute in range(8):
        when = (start + timedelta(minutes=minute)).isoformat()
        q = future_quote(when, bid=str(1450 + minute * 10), ask=str(1451 + minute * 10))
        b.store.add_quote(q)
    native = [datetime.fromisoformat(q.observed_at) + timedelta(seconds=1)]
    def actual_clock():
        native[0] += timedelta(microseconds=100)
        return native[0].isoformat()
    b.clock_fn = actual_clock
    b.on_quote(q)
    payload, original_hash = _snapshots(b.store)[0]
    assert payload["decision"]["final_result"] == "OPENED_SIMULATED"
    assert payload["runtime"]["strategy_id"] == "futures-dlr-paper-v1"
    assert payload["runtime"]["strategy_version"] == "futures-dlr-paper-v1"
    stages = [datetime.fromisoformat(payload[key]) for key in
              ("signal_at", "decision_at", "intent_at", "entry_fill_committed_at")]
    assert stages == sorted(stages) and len(set(stages)) == 4
    with b.store.connect() as connection:
        raw = connection.execute("SELECT payload_json,payload_sha256 FROM decision_evidence_snapshots ORDER BY rowid").fetchall()
    assert len(raw) == 2
    admission = json.loads(raw[0][0])
    assert admission["capture_phase"] == "ATOMIC_PAPER_ADMISSION"
    assert admission["entry_fill_committed_at"] is None
    assert admission["native_decision_key"] == payload["decision_key"]
    assert payload["inputs_used"]["financial_admission_snapshot_sha256"] == raw[0][1]
    assert datetime.fromisoformat(admission["intent_at"]) <= datetime.fromisoformat(admission["captured_at"]) <= stages[-1]
    captured = payload["inputs_used"]["entry_signal_inputs"]
    assert captured["price_sample_status"] == "NATIVE_EXACT_VECTOR"
    assert [row["price"] for row in captured["price_samples"]] == [str(1450 + i * 10) for i in range(8)]
    assert captured["cash_multiplier"] == "1000" and captured["fee_provenance"].startswith("PAPER_ESTIMATE:")
    assert datetime.fromisoformat(captured["eod_at"]).hour == 14
    assert datetime.fromisoformat(captured["eod_at"]).minute == 50
    assert captured["quantity"] == payload["inputs_used"]["quantity"]
    with b.store.connect() as connection:
        connection.execute("UPDATE market_snapshots SET last='1'")
    assert _snapshots(b.store)[0][1] == original_hash
    assert b.store.open_positions() == []
    assert payload["runtime"]["real_money_authorized"] is False
