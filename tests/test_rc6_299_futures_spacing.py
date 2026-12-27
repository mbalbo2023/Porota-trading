"""Sequenced A3 trades may be sampled only by their existing event clocks."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker, PaperStore
from rc6_futures_visor import SOURCE, VisorFuturesFeed
from tests.test_rc6_visor_futures import frame, instant


AT = instant("17:18:02")
DENSE = tuple(range(570, -1, -30))
SPACED = tuple(range(420, -1, -60))


def replay(tmp_path, monkeypatch, offsets=DENSE, *, minimum=8):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store = PaperStore(str(tmp_path / "paper.sqlite"))
    broker = PaperBroker(store, clock_fn=lambda: AT.isoformat(), signal_min_samples=minimum)
    feed = broker.a3_future_feed = VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    feed.start_session(AT - timedelta(seconds=max(offsets) + 2))
    for i, offset in enumerate(offsets):
        received = AT - timedelta(seconds=offset)
        trade = received - timedelta(seconds=1)
        feed.record(frame(100 + i, trade.strftime("%H:%M:%S")), received)
        quote = feed.active_quotes(received)["DLR/ENE27"]
        store.add_quote(quote)
    return broker, quote


@pytest.mark.parametrize("offsets,expected", [
    (DENSE, SPACED),
    ((635, 570, 500, 420, 365, 301, 230, 171, 120, 60, 0), (570, 500, 365, 301, 230, 120, 60, 0)),
    (SPACED, SPACED),
])
def test_exact_visor_vector_reaches_unchanged_score_without_fabricating_events(tmp_path, monkeypatch, offsets, expected):
    broker, q = replay(tmp_path, monkeypatch, offsets)
    action, score, reason, features = broker._future_score(q, AT.isoformat(), {}, {})
    assert (action, reason) == ("HOLD", "FUTURES_SCORE_BELOW_VERSIONED_THRESHOLD")
    assert score == Decimal("0.5") - (q.ask / q.bid - 1) * 10
    inputs = features["entry_signal_inputs"]
    assert inputs["source"].startswith(SOURCE)
    samples = inputs["price_samples"]
    assert [r["source_row_id"] for r in samples] == [offsets.index(n) + 1 for n in expected]
    assert samples[-1]["source_at"] == q.trade_at and samples[-1]["price"] == str(q.last)
    assert all(r["metadata_source"] == SOURCE for r in samples)
    contract = inputs["temporal_contract"]
    assert contract["temporal_ready"] and contract["safety_floor_seconds_per_interval"] == 60
    assert contract.get("vector_selection") == ("A3_VISOR_MINIMUM_EVENT_SPACING_V1" if offsets != SPACED else None)


def test_visor_evidence_reaches_shadow_without_reusing_a_ppi_source(tmp_path, monkeypatch):
    from be_paper_engine import _decision_evidence_payload
    from rc6_shadow_runtime.entry_signals import _project

    broker, q = replay(tmp_path, monkeypatch)
    action, score, reason, features = broker._future_score(q, AT.isoformat(), {}, {})
    features["performance_lineage"] = {
        "signal_at": AT.isoformat(), "decision_at": AT.isoformat(), "strategy_id": "futures-dlr-paper-v1",
        "strategy_version": "futures-dlr-paper-v1", "configuration_fingerprint": "a" * 64}
    receipt = _decision_evidence_payload(q, "fixture", "NOT_CANDIDATE", "NOT_USED", "NOT_EVALUATED",
                                         action, reason, None, features, action=action, score=score, include_iol=False)
    projection = _project(receipt, {"registered_at": (AT - timedelta(hours=1)).isoformat(),
                                    "max_age_seconds": 120, "registry_sha256": "a" * 64})
    assert projection["quote"]["source"] == SOURCE
    assert projection["native_price_samples"] == features["entry_signal_inputs"]["price_samples"]
    assert projection["baseline_signal"]["action"] == "HOLD"


@pytest.mark.parametrize("defect", ["identity", "source", "provider", "clock", "known", "id", "revision",
                                    "trade", "session", "contract", "terminal", "profile"])
def test_recovery_cannot_discard_invalid_or_unavailable_evidence(tmp_path, monkeypatch, defect):
    broker, q = replay(tmp_path, monkeypatch)
    vector = broker.store.signal_prices(q, AT)
    first = vector.observations[0]  # Not one of the eight that would be scored.
    if defect == "identity":
        first["symbol"] = "DLR/FEB27"
    elif defect == "source":
        first["source"] = "SHADOW"
    elif defect == "provider":
        first["metadata_source"] = "PPI_CATALOG:TEST"
    elif defect == "clock":
        first["source_at"] = (AT - timedelta(hours=2)).isoformat()
    elif defect == "known":
        first["known_at"] = (AT + timedelta(seconds=1)).isoformat()
    elif defect == "id":
        first["source_row_id"] = vector.observations[1]["source_row_id"]
    elif defect == "revision":
        first["received_at"] = first["known_at"] = AT.isoformat()
    elif defect == "trade":
        first["price"] = "1.00001"
        vector[0] = Decimal(first["price"])
    elif defect == "session":
        broker.a3_future_feed.invalidate("A3_VISOR_DISCONNECTED")
    elif defect == "contract":
        with broker.store.connect() as db:
            db.execute("UPDATE market_snapshots SET contract_json=NULL WHERE id=1")
        vector = broker.store.signal_prices(q, AT)
    elif defect == "terminal":
        vector[-1] = Decimal("1681")
        vector.observations[-1]["price"] = "1681"
    else:
        monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    monkeypatch.setattr(broker.store, "signal_prices", lambda *a, **kw: vector)
    action, _, reason, features = broker._future_score(q, AT, {}, {})
    assert action == "HOLD" and reason.startswith(("SIGNAL_", "FUTURES_NATIVE_WARMUP"))
    assert "vector_selection" not in features["entry_signal_inputs"]["temporal_contract"]


def test_superseded_event_is_not_revived_and_later_revision_is_not_backdated(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, SPACED)
    broker.store.add_quote(replace(q, last_kind="UNKNOWN", observed_at=(AT + timedelta(seconds=1)).isoformat()))
    assert len(broker.store.signal_prices(q, AT)) == 8
    assert len(broker.store.signal_prices(q, AT + timedelta(seconds=1))) == 7


def test_insufficient_history_and_excessive_gaps_stay_blocked(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, minimum=11)
    assert broker._future_score(q, AT, {}, {})[2] == "SIGNAL_EVENT_SPAN_INSUFFICIENT"
    broker.signal_min_samples = 8
    broker.trade_max_age_seconds = 59
    assert broker._future_score(q, AT, {}, {})[2] == "SIGNAL_EVENT_SPAN_INSUFFICIENT"
    broker.trade_max_age_seconds = 900
    broker.signal_min_samples = 21
    assert broker._future_score(q, AT, {}, {})[2] == "FUTURES_NATIVE_WARMUP_INCOMPLETE"
