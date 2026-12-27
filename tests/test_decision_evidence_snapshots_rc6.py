from dataclasses import replace
from datetime import datetime, timedelta
import json
from decimal import Decimal

from be_paper_engine import PaperBroker, PaperStore, Quote


def quote():
    return Quote(
        symbol="GGAL", asset_class="ACCIONES", settlement="A-24HS",
        last=Decimal("100"), bid=Decimal("99"), ask=Decimal("101"),
        bid_size=Decimal("10"), ask_size=Decimal("12"),
        observed_at="2026-09-19T14:00:00+00:00",
        currency="ARS", market="BYMA", book_at="2026-09-19T14:00:00+00:00",
        trade_at="2026-09-19T14:00:00+00:00", last_kind="TRADE",
    )


def test_gate_evidence_is_contemporaneous_redacted_and_immutable(tmp_path):
    store = PaperStore(str(tmp_path / "paper.db"))
    first = {
        "score": "0.70",
        "source_state": {"iol": "USED", "ppi": "USED"},
        "api_token": "must-not-persist",
    }
    store.record_gates(
        quote(), "decision-1", "APPROVE", "NOT_USED", "APPROVE",
        "OPENED_SIMULATED", "fixture", paper_id="PAPER-1", detail=first,
    )
    with store.connect() as c:
        row = c.execute(
            "SELECT captured_at,schema_version,payload_sha256,payload_json "
            "FROM decision_evidence_snapshots WHERE decision_key='decision-1'"
        ).fetchone()
    payload = json.loads(row["payload_json"])
    assert row["captured_at"] == quote().observed_at
    assert row["schema_version"] == "rc6.decision-inputs.v1"
    assert len(row["payload_sha256"]) == 64
    assert payload["quote_used"]["ask"] == "101"
    assert payload["inputs_used"]["api_token"] == "[REDACTED]"
    assert "iol" not in payload["inputs_used"]
    assert payload["runtime"]["real_money_authorized"] is False

    # The mutable gate projection may be refreshed on retry, but its first
    # contemporaneous evidence record is append-only.
    store.record_gates(
        quote(), "decision-1", "APPROVE", "NOT_USED", "BLOCKED",
        "BLOCKED", "retry", detail={"score": "0.01"},
    )
    with store.connect() as c:
        after = c.execute(
            "SELECT payload_json FROM decision_evidence_snapshots WHERE decision_key='decision-1'"
        ).fetchone()["payload_json"]
    assert after == row["payload_json"]


def test_evidence_snapshot_does_not_need_a_paper_position(tmp_path):
    store = PaperStore(str(tmp_path / "paper.db"))
    store.record_gates(
        quote(), "decision-blocked", "APPROVE", "VETO", "NOT_EVALUATED",
        "BLOCKED", "blocked before simulated position", detail={"samples": 8},
    )
    with store.connect() as c:
        count = c.execute("SELECT COUNT(*) FROM decision_evidence_snapshots").fetchone()[0]
    assert count == 1



def test_hold_snapshot_captures_only_local_factual_input(tmp_path):
    store = PaperStore(str(tmp_path / "paper.db"))
    assert store.record_decision(
        "decision-hold", quote(), "HOLD", Decimal("0.12"), "no candidate",
        {"score": "0.12"},
    )
    with store.connect() as c:
        payload = json.loads(c.execute(
            "SELECT payload_json FROM decision_evidence_snapshots "
            "WHERE decision_key='decision-hold'"
        ).fetchone()["payload_json"])
    assert payload["decision"]["action"] == "HOLD"
    assert payload["decision"]["final_result"] == "HOLD"
    assert "iol" not in payload["inputs_used"]


def test_hold_records_only_the_checks_that_ran_and_the_first_veto(tmp_path, monkeypatch):
    import be_paper_engine
    from rc6_counterfactual_close import _input_clock_error
    from rc6_decision_evidence_report import _canonical_hash

    monkeypatch.setattr(be_paper_engine, "paper_entry_hold_reason", lambda _: "")
    monkeypatch.setattr(be_paper_engine, "_family_operable", lambda _: True)
    q = quote()
    at = datetime.fromisoformat(q.observed_at) + timedelta(seconds=1)
    store = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(store, clock_fn=lambda: at)
    monkeypatch.setattr(broker, "admission_error", lambda *_: "")
    calls = []

    def empty_series(*args, **kwargs):
        calls.append(1)
        return []

    monkeypatch.setattr(store, "signal_prices", empty_series)
    broker.on_quote(replace(q, symbol="DENIED"), allow_new_openings=False,
                    opening_block_reason="SCANNER_PATH_HOLD")
    broker.on_quote(replace(q, symbol="QUOTE", opening_block_reason="PROVIDER_HOLD"))
    broker.on_quote(q)
    assert calls == [1]

    with store.connect() as connection:
        stored = connection.execute("SELECT payload_json,payload_sha256 FROM decision_evidence_snapshots").fetchall()
    payloads = {}
    for row in stored:
        payload = json.loads(row["payload_json"])
        assert _canonical_hash(payload) == row["payload_sha256"]
        assert payload["decision"]["final_result"] == "HOLD"
        payloads[payload["decision"]["symbol"]] = payload
    assert set(payloads) == {"DENIED", "QUOTE", q.symbol}
    rejected = payloads["DENIED"]
    assert rejected["signal_at"] is None
    assert not _input_clock_error(rejected, rejected["quote_used"], rejected["captured_at"], at)
    trace = rejected["inputs_used"]["entry_gate_trace"]
    assert (trace["stage"], trace["first_veto"]) == ("PRE_SIGNAL", "SCANNER_PATH_HOLD")
    assert [check["gate"] for check in trace["checks"]] == ["OPENING_AUTHORITY"]
    trace = payloads["QUOTE"]["inputs_used"]["entry_gate_trace"]
    assert (trace["stage"], trace["first_veto"]) == ("PRE_SIGNAL", "PROVIDER_HOLD")
    assert trace["checks"][-1] == {"gate": "QUOTE_OPENING", "passed": False,
                                   "inputs": {"reason": "PROVIDER_HOLD"}}
    warmup = payloads[q.symbol]["inputs_used"]
    trace = warmup["entry_gate_trace"]
    assert (trace["stage"], trace["first_veto"]) == ("SIGNAL_INPUTS", "SIGNAL_WARMUP")
    assert all(check["passed"] for check in trace["checks"][:-1])
    assert trace["checks"][-1]["inputs"] == {
        "minimum": broker.signal_min_samples, "samples": 0, "window_minutes": broker.signal_window_minutes}
    assert "hard_safety" not in warmup and "candidate" not in warmup


def test_native_a3_future_retains_exact_book_evidence_without_reading_iol_cache(tmp_path):
    from hashlib import sha256
    from contextlib import closing
    from rc6_futures_visor import VisorFuturesFeed
    from tests.test_rc6_visor_futures import frame, instant

    feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(instant('17:11:00'))
    feed.record(frame(281258, '17:11:01'), instant('17:11:02'))
    q = feed.active_quotes(instant('17:11:03'))['DLR/ENE27']
    store = PaperStore(str(tmp_path / "paper.db"))
    assert store.record_decision('a3-native', q, 'HOLD', Decimal('0.12'), 'fixture', {})
    assert store.record_decision('spot', quote(), 'HOLD', Decimal('0.12'), 'fixture', {})
    with closing(store.connect()) as db:
        row = db.execute("SELECT payload_json,payload_sha256 FROM decision_evidence_snapshots WHERE decision_key='a3-native'").fetchone()
        evidence = json.loads(row['payload_json'])
        assert sha256(row['payload_json'].encode()).hexdigest() == row['payload_sha256']
        assert evidence['schema'] == 'rc6.decision-inputs.v1'
        assert evidence['quote_used']['a3_book_evidence'] == q.a3_book_evidence
        assert evidence['quote_used']['financial_contract']['symbol'] == q.symbol
        assert evidence['decision']['final_result'] == 'HOLD'
        assert evidence['runtime']['real_money_authorized'] is False
        assert 'iol' not in evidence['inputs_used']
        spot = json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots WHERE decision_key='spot'").fetchone()[0])
        assert 'iol' not in spot['inputs_used']
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0
